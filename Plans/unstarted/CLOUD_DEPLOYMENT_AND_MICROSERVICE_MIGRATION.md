### Phase 5: Cloud Deployment & Microservices Migration (Week 5-7)

**Goal:** Deploy as a web application accessible from anywhere, and incrementally decompose the monolith into independently deployable services where it provides real operational value.

#### Architecture Philosophy

The natural split for this application is **ingestion vs. query/API**, with a corresponding frontend split:

**Backend services:**
- **Ingestion service** — long-running, bursty (a lawyer uploads documents occasionally); ideal for a job queue worker model
- **Query/API service** — latency-sensitive, stateless, horizontally scalable; the user-facing service
- ~~**Embedding service**~~ — **eliminated.** The original rationale was GPU isolation: both services needed to share one bge-m3 model load rather than each loading 1.5GB into VRAM. With `VoyageEmbedder`, there is no model, no GPU, no shared state — just an HTTP client that calls the Voyage API. Both services instantiate `VoyageEmbedder` independently. The embedder code lives in `packages/shared/embedder/` as importable library code, not a deployable container.

**Frontend applications:**
- **Query app** (`frontend/`) — the existing React app, simplified: the left sidebar becomes a read-only document-scope selector (click a document or bundle to scope the query; no upload UI). Document management is not the job of the research tool.
- **Ingestion app** (`frontend-ingestion/`) — a new, separate React app with a full-page document management UI: upload PDFs, create and manage bundles, track ingestion job status, delete documents. This is the librarian's interface; the lawyer uses the query app.

Both frontend apps talk to the same backend API — they can be split before or after the backend service split, independently of each other.

**Do not split prematurely.** Steps 1–2 below (Phase 5A) are foundational — containerize and externalize state first. Steps 3–5 (Phase 5B) are the actual service splits — only proceed when scaling demands justify the operational overhead.

#### Monorepo Structure

Keep all services in one git repository. Claude Code operates within a working directory; a monorepo preserves full cross-service visibility for features that touch both ingestion and query. A polyrepo would require separate sessions and shared schema packages to stay in sync — noticeably more friction for LLM-assisted development.

```
sip-document-analyzer/
├── frontend/             # Query app — research assistant UI (scope selector, conversation)
├── frontend-ingestion/   # Ingestion app — document management UI (upload, bundles, status)
├── services/             # (Phase 5B) backend service split
│   ├── ingestion/        # PDF processing, chunking, embedding storage
│   └── query/            # Retrieval, reranking, LLM, agent, REST API
├── packages/
│   └── shared/           # Cross-service code (Phase 5B)
│       ├── models/       # Pydantic schemas (from app/models/)
│       ├── cost/         # CostTracker class and price table (from app/cost/)
│       ├── db/           # ChromaDB client + document/bundle registry (from app/db/vector_store.py)
│       └── embedder/     # BaseEmbedder interface + VoyageEmbedder (from app/ingestion/embedder.py) — shared library, not a service
├── docker-compose.yml    # Orchestrates all containers locally
├── PROJECT_PLAN.md
└── CLAUDE.md
```

In Phase 5A the `app/` monolith stays intact — only the infrastructure layer changes. The frontend split and the backend `services/` split both happen in Phase 5B and can be done independently of each other.

**What belongs in `packages/shared/`:**

| Module | Shared? | Reason |
|---|---|---|
| `app/models/` | yes | API schemas used across service boundaries |
| `app/cost/tracker.py` + `stats.py` | yes — code only | price table and `CostTracker` class are identical for both services; duplicating them means keeping two price tables in sync when API pricing changes |
| `app/config.py` | partial | each service gets its own config class, but common settings (model names, cost log paths) can inherit from a shared `BaseSettings` |

**Cost tracking strategy — shared code, separate log files:**

Both services make LLM API calls and need cost attribution, but they have distinct budgets: ingestion cost is per-document (figure/table/entity extraction); query cost is per-session (agent turns, synthesis, streaming). Keep these separate so each can be reported and budgeted independently.

- The `CostTracker` class, `UsageRecord` schema, and price table live in `packages/shared/cost/` — one place to update when API pricing changes
- Each service instantiates its own `CostTracker` pointing to its own log file: `ingestion_usage.jsonl` and `query_usage.jsonl`
- The `call_type` field already draws the boundary: `figure_extraction` / `table_extraction` / `entity_extraction` are ingestion; `agent_turn` / `stream_query` / `agent_synthesis` are query
- `stats.py` accepts a `--log` path argument and can be run against either file individually
- **Local dev (Docker Compose):** each service writes to its own file in a mounted `./data/logs/` volume — no coordination needed
- **Production (Phase 5C):** each service emits cost records to stdout as structured JSON; aggregate in CloudWatch / Cloud Logging per service. The JSONL files become dev-only artifacts.

---

#### Phase 5A: Containerize & Externalize State

**Step 1 — ChromaDB Server Mode**

Tool: `chromadb` server (already a dependency; no new packages needed)

ChromaDB supports a networked server mode out of the box. Switching to it decouples the vector store from the application process — the first prerequisite for any service split — with zero changes to business logic.

- [x] Run ChromaDB as a standalone process: `docker compose up chromadb` (port 8001 on host)
- [x] Update `app/db/vector_store.py` to use `chromadb.HttpClient(host, port)` instead of `PersistentClient`
- [x] Add `CHROMA_HOST` and `CHROMA_PORT` settings to `app/config.py`
- [x] Tests remain on `EphemeralClient` for isolation; only the production path changes
- [x] Verified: app connected via HttpClient, documents listed correctly

**Step 2 — Docker Compose (containerize the monolith first)**

Tools: Docker, Docker Compose

Notes from implementation:
- Runtime base: `python:3.11-slim` (multi-arch) rather than `nvidia/cuda` — PyTorch CUDA wheels bundle their own runtime; GPU passthrough handled by NVIDIA Container Toolkit on the host
- GPU config split into `docker-compose.gpu.yml` override (used on RTX 4090 / Linux server); base file works on Mac and CPU-only machines
- `docker-compose.gpu.yml` for GPU machines; production will use voyage-law-2 API (no GPU needed)
- ChromaDB 1.5.1 uses `/data` (not `/chroma/chroma`) and `/api/v2/heartbeat` (not v1)
- `HF_HOME` volume added for HuggingFace model cache persistence
- Full image build not done on Mac (CUDA .venv ~10GB); verified via `docker compose up chromadb` + local uvicorn instead

- [x] Write `Dockerfile` (multi-stage: ubuntu builder + python:3.11-slim runtime; platform linux/amd64)
- [x] Write `docker-compose.yml` with two services: `app` and `chromadb`
- [x] Write `docker-compose.gpu.yml` override for GPU machines
- [x] Mount `./data/documents`, `./data/chroma`, `./data/logs`, `./data/model-cache` as volumes
- [x] Write `docker-compose.dev.yml` override for local development (hot reload, mounted source)
- [x] Verified: ChromaDB container started, app connected via HttpClient, `/api/documents` returned correct data

---

#### Phase 5B: Extract Services (when scaling demands it)

**Step 2.5 — Frontend Split**

The two frontend apps can be created as soon as Phase 5A is complete (or even earlier — they both point to the same monolith API). This split is independent of the backend service split.

**Query app (`frontend/`) — changes:**
- Remove `DocumentUpload` component and all upload-related props/state from `Sidebar` and `App`
- Remove `ingestionJob`, `isUploading`, `uploadError` state from `useDocuments` (or keep the hook but remove it from the query app's dependency tree)
- Remove `onUpload`, `onDelete`, `onCreateBundle`, `onDeleteBundle`, `onAssignToBundle`, `onRemoveFromBundle` from `Sidebar` props
- `DocumentLibrary` becomes read-only: clicking a document or bundle sets the query scope; no delete button
- `BundleManager` modal is removed (it's a management tool, not a research tool)
- The left sidebar communicates one thing to the user: "which documents am I searching right now"

**Ingestion app (`frontend-ingestion/`) — new Vite/React project:**
- Full-page layout (no conversation panel) — the whole screen is document management
- Upload zone with drag-and-drop, multi-file support
- Ingestion job status tracking (progress, errors)
- Document library with full CRUD: rename, delete, view metadata
- Bundle management: create, edit, assign documents, set master document, delete
- Links or navigates to the query app when the user wants to start researching

- [x] Strip upload/management UI from `frontend/` query app (sidebar becomes scope-only); added "Manage Documents ↗" link to ingestion app
- [x] Create `frontend-ingestion/` as a new Vite/React/TypeScript project (port 5174)
- [x] Implement full document management UI in `frontend-ingestion/`: upload zone, ingestion progress, document list with delete, bundle management modal
- [x] Both apps proxy `/api` to the same backend at `localhost:8000`; CORS updated to allow both ports
- [x] Verify: upload a document in ingestion app → it appears in query app sidebar → query it end-to-end

---

**Step 3 — Implement VoyageEmbedder (replaces TEI)**

> **Decision:** HF TEI self-hosting is eliminated. We use `voyage-law-2` via API everywhere — dev and prod. This avoids GPU-dependent infrastructure entirely (no TEI container, no CUDA image, no GPU passthrough in Docker). The `voyage-law-2` model is purpose-built for legal retrieval, outperforms `bge-m3` on legal benchmarks, and the Voyage API provides 50M free tokens for extensive testing. This also completes the deferred Phase 4 backlog item.

**What changes:**
- `VoyageLawEmbedder` stub in `app/ingestion/embedder.py` → renamed `VoyageEmbedder` and fully implemented
- `pyproject.toml` → add `voyageai` dependency
- `.env.example` → `EMBEDDING_PROVIDER=voyage` as default; `VOYAGE_API_KEY` required
- `tests/test_embedder.py` → remove `NotImplementedError` test; add `TestVoyageEmbedder` class with mocked client

**Design decisions baked in:**
- **Asymmetric embedding:** `input_type="document"` for chunks at ingest time, `input_type="query"` for queries at retrieval time. Voyage's recommended practice — the model produces different representations optimized for each role.
- **Batch size 128:** Voyage API maximum per request. No CUDA memory management needed (it's HTTP).
- **No threading lock:** Voyage calls are network I/O, inherently thread-safe. The `threading.Lock` used in `LocalEmbedder` for CUDA safety is not needed here.
- **`embedding_dim` = 1024:** Fixed for `voyage-law-2` and `voyage-3` family; not runtime-queryable from the API, so it's a class constant.

**Implementation steps:**
- [x] Add `voyageai` to `pyproject.toml` via `uv add voyageai`
- [x] Rename `VoyageLawEmbedder` → `VoyageEmbedder` throughout `app/ingestion/embedder.py`
- [x] Implement `__init__`: instantiate `voyageai.Client(api_key=settings.voyage_api_key)`; raise `RuntimeError` if key is missing
- [x] Implement `embed_chunks`: batch texts in groups of 128, call `client.embed(texts, model=..., input_type="document")`, return `EmbeddedChunk` list
- [x] Implement `embed_query`: call `client.embed([query], model=..., input_type="query")`, return `embeddings[0]`
- [x] Update factory `get_embedder()` to reference renamed class
- [x] Remove `test_get_embedder_voyage_raises_not_implemented` from `tests/test_embedder.py`
- [x] Add `TestVoyageEmbedder` with 8 unit tests (all mocked — no real API calls): `test_embedding_dim_is_1024`, `test_embed_query_calls_voyage_with_query_input_type`, `test_embed_chunks_calls_voyage_with_document_input_type`, `test_embed_chunks_batches_correctly`, `test_embed_chunks_returns_embedded_chunks_with_correct_metadata`, `test_embed_chunks_empty_returns_empty`, `test_raises_if_no_api_key`, `test_get_embedder_returns_voyage_embedder`
- [x] Set `EMBEDDING_PROVIDER=voyage` as default in `.env.example`

**Downstream impact (Step 4):**
- `app/ingestion/embedder.py` → `packages/shared/embedder/` in the service split still applies, but ships `VoyageEmbedder` instead of `TEIEmbedder`
- No GPU container in `docker-compose.yml`; no TEI service needed at any phase
- `HybridRetriever` depends only on `BaseEmbedder` — no changes needed there

**Step 4 — Split Ingestion Service + Job Queue**

Tools: Celery, Redis

Ingestion is long-running (minutes per PDF), GPU-heavy, and has no real-time latency requirement — the right profile for a job queue worker. The query service is the user-facing, latency-sensitive half.

BM25 index handling: the BM25 pickle file cannot be shared across processes cleanly. The query service rebuilds its BM25 index from ChromaDB on startup — fast (seconds at this scale). Elasticsearch/OpenSearch is the upgrade path if BM25 rebuild becomes a bottleneck.

- [x] Create `services/ingestion/` and `services/query/`; move code from `app/` following the monorepo structure above
- [x] Extract `packages/shared/` with all cross-service modules:
  - `app/models/schemas.py` → `packages/shared/models/` — Pydantic schemas used across service boundaries
  - `app/cost/` → `packages/shared/cost/` — `CostTracker` class and price table; each service instantiates its own tracker with its own log path (`ingestion_usage.jsonl` / `query_usage.jsonl`)
  - `app/db/vector_store.py` → `packages/shared/db/` — ChromaDB client and document/bundle registry; ingestion writes, query reads, neither owns it
  - `app/ingestion/embedder.py` → `packages/shared/embedder/` — `BaseEmbedder` interface + `VoyageEmbedder`; both services call the Voyage API through this abstraction (established in Step 3)
- [x] Add Redis to `docker-compose.yml`; add Celery worker to the ingestion service
- [x] Replace synchronous ingestion in `documents_api.py` with Celery task dispatch; return a `job_id` immediately
- [x] Add `GET /api/documents/{job_id}/status` endpoint for polling ingestion progress (`/jobs/{job_id}` updated to use Celery AsyncResult + Redis metadata)
- [x] Query service: rebuild BM25 index on startup by fetching all chunk texts from ChromaDB (`BM25Index.rebuild_from_vector_store()` + `ChromaVectorStore.get_all_chunks()`; called in lifespan)
- [x] Verify: upload PDF → job queued → worker processes it → query service retrieves from ChromaDB → end-to-end answer

---

#### Phase 5C: Cloud Infrastructure

**Account & CLI Setup**
- [x] Choose cloud provider (AWS) and create an account — us-east-1, MFA on root, $50/month billing alert
- [x] Create IAM user `sip-admin` with AdministratorAccess; install and configure AWS CLI (`aws configure`)
- [x] Create ECR repository `sip-analyzer` (image scanning enabled) — `214908667746.dkr.ecr.us-east-1.amazonaws.com/sip-analyzer`
- [x] Create IAM roles with least-privilege permissions:
  - `sip-ecs-execution-role` — ECR pull, CloudWatch logs, Secrets Manager read (`sip/*`)
  - `sip-ecs-task-role` — minimal; S3 and other app permissions added in Session 2
  - `sip-github-actions-role` — OIDC (no access keys), ECR push, ECS deploy
- [x] Store secrets in AWS Secrets Manager: `sip/anthropic-api-key`, `sip/voyage-api-key`
- [x] Create a Sentry account and note the project DSN (project: sip-analyzer)
- [x] Add required secrets to GitHub Actions: `AWS_ROLE_ARN`, `AWS_REGION`, `ECR_REGISTRY`

**Compute**
- [x] Provision ECS cluster (Fargate) with two services: `sip-query-service` and `sip-worker-service`
- [x] `sip-query-service` — runs `uvicorn query.main:app`; stateless, scales with concurrent users
- [x] `sip-worker-service` — runs `celery -A ingestion.celery_app worker`; bursty, scales with queue depth
- [x] No GPU instances needed — embeddings use `voyage-law-2` API via `VoyageEmbedder` (HTTP client, no model to load)
- [x] ALB provisioned (`sip-alb-43162014.us-east-1.elb.amazonaws.com`); routes traffic to query service
- [x] ElastiCache Redis provisioned for Celery broker + result backend
- [x] EFS provisioned for uploaded PDFs (`/app/data/documents` mount in both containers)

**Storage**
- [x] Implement pgvector backend in `shared/db/vector_store.py` — `PGVectorStore` replaces `ChromaVectorStore`; alias kept for backwards compatibility. SQL + `<=>` cosine similarity; HNSW index; FK constraints; ON CONFLICT idempotent upserts.
- [x] Schema DDL in `shared/db/schema.sql` — `CREATE EXTENSION IF NOT EXISTS vector` runs automatically on first connection via `PGVectorStore._ensure_schema()`. No manual RDS migration step needed.
- [x] ChromaDB dependency removed (`pyproject.toml`); replaced with `psycopg2-binary`.
- [x] `shared/config.py` — `DATABASE_URL` setting added; `CHROMA_*` settings removed.
- [x] No data migration needed — only 1 test document in ChromaDB; will re-ingest via the deployed app.
- [x] Tests updated: `test_vector_store.py`, `test_bundle_service.py`, `test_retriever.py`, `test_ingestion_service.py` all use `DATABASE_TEST_URL`; skip gracefully when env var is unset.
- [x] Provision RDS PostgreSQL 16 on AWS (`scripts/aws/setup_compute.sh` — Step 4); pgvector extension auto-enabled on first connection via `_ensure_schema()`
- [x] EFS for uploaded PDFs only (documents access point); no EFS volume for vector data
- [ ] Create S3 bucket for document storage (future: replace EFS upload volume with S3)
- [ ] BM25 at scale (if needed): provision AWS OpenSearch Service — replaces the pickle file

**Frontend Deployment**
- [x] Deploy query frontend to Vercel (`legal-document-analyzer-olive.vercel.app`); `vercel.json` rewrites `/api/*` to ALB server-side
- [x] Deploy ingestion frontend to Vercel (`sip-squirrel-ingester.vercel.app`); same ALB rewrite
- [x] End-to-end verified: upload PDF via ingestion app → ingested by Celery worker → queried via query app → citations returned correctly

**Authentication**
- [x] Implement JWT-based auth in FastAPI (`python-jose`): login endpoint, token validation middleware
- [x] Protect all `/api/*` routes behind the auth middleware
- [ ] Consider Auth0 or AWS Cognito if multi-tenant SaaS becomes a goal (see "Future Productization Notes" in CLAUDE.md)
- [x] Add login screens to both frontends (query app + ingestion app); SSE streaming updated to send `Authorization: Bearer` header

**CI/CD**
- [x] Write `.github/workflows/test.yml`: on push → `uv run pytest`
- [x] Write `deploy-query.yml` and `deploy-ingestion.yml` with path-based triggers — only the affected image rebuilds on each push to main
- [x] Verify ECR push pipeline end-to-end: Docker build + push to ECR confirmed working

**Image Split — Query vs. Ingestion**

- [x] Create `Dockerfile.query` — uvicorn entry point, no libgl1
- [x] Create `Dockerfile.ingestion` — Celery entry point, includes libgl1 for PyMuPDF
- [x] Delete original `Dockerfile`
- [x] Create second ECR repository `sip-ingestion`
- [x] Replace `deploy.yml` with `deploy-query.yml` and `deploy-ingestion.yml`, each with path filters scoped to their service + `packages/shared/` + `data/`
- [x] Update `docker-compose.yml` to reference `Dockerfile.query` and `Dockerfile.ingestion`

**Monitoring**
- [x] Add JSON log formatter to the Python `logging` config for cloud log aggregation (`shared/logging_config.py`; set `LOG_FORMAT=json` in ECS for CloudWatch Logs Insights)
- [x] Wire `data/logs/usage.jsonl` cost tracking to a cloud log sink (`shared/cost/tracker.py` — CloudWatch Logs sink when `CLOUDWATCH_COST_LOG_GROUP` is set; stream `usage/{YYYY-MM-DD}`)
- [x] Configure Sentry SDK in the FastAPI app (`query/main.py` — init skipped when `SENTRY_DSN` is empty; also wired in Celery worker via `configure_logging`)
- [x] Set up a basic uptime check: CloudWatch alarm `sip-api-unhealthy-hosts` — fires when `UnHealthyHostCount >= 1` for 2 min on the ALB target group

#### Key Learning Concepts:
- Incremental decomposition: containerize before splitting, split before distributing
- Shared state is the hardest part of microservices — externalize it first (ChromaDB server mode, then pgvector)
- Monorepo vs. polyrepo trade-offs for LLM-assisted development
- API-based embedding (Voyage AI) vs. self-hosted GPU serving (HF TEI) — trade-off: cost-per-call vs. infra complexity
- Async job queues for long-running ML workloads (Celery + Redis)
- Productionizing AI applications: cost, security, observability
- Security considerations for legal documents
