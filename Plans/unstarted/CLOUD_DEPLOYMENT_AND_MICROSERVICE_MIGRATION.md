### Phase 5: Cloud Deployment & Microservices Migration (Week 5-7)

**Goal:** Deploy as a web application accessible from anywhere, and incrementally decompose the monolith into independently deployable services where it provides real operational value.

#### Architecture Philosophy

The natural split for this application is **ingestion vs. query/API**, with a corresponding frontend split:

**Backend services:**
- **Ingestion service** — long-running, GPU-heavy, bursty (a lawyer uploads documents occasionally); ideal for a job queue worker model
- **Query/API service** — latency-sensitive, stateless, horizontally scalable; the user-facing service
- **Embedding service** — shared GPU resource; both ingestion (at store time) and query (at retrieval time) need the same embedder; best isolated as its own container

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
│   └── shared/           # Pydantic schemas shared across services (Phase 5B)
├── docker-compose.yml    # Orchestrates all containers locally
├── PROJECT_PLAN.md
└── CLAUDE.md
```

In Phase 5A the `app/` monolith stays intact — only the infrastructure layer changes. The frontend split and the backend `services/` split both happen in Phase 5B and can be done independently of each other.

---

#### Phase 5A: Containerize & Externalize State

**Step 1 — ChromaDB Server Mode**

Tool: `chromadb` server (already a dependency; no new packages needed)

ChromaDB supports a networked server mode out of the box. Switching to it decouples the vector store from the application process — the first prerequisite for any service split — with zero changes to business logic.

- [ ] Run ChromaDB as a standalone process: `chroma run --path ./data/chroma --port 8001`
- [ ] Update `app/db/vector_store.py` to use `chromadb.HttpClient(host, port)` instead of `PersistentClient`
- [ ] Add `CHROMA_HOST` and `CHROMA_PORT` settings to `app/config.py`
- [ ] Tests remain on `EphemeralClient` for isolation; only the production path changes
- [ ] Verify: ingest a document, query it — identical results as before

**Step 2 — Docker Compose (containerize the monolith first)**

Tools: Docker, Docker Compose

Containerize the existing monolith before splitting it. Getting multi-container orchestration working with a single app service is far easier than debugging it while simultaneously refactoring the app.

- [ ] Write `Dockerfile` for the FastAPI app (multi-stage: builder + runtime; CUDA base image for GPU)
- [ ] Write `docker-compose.yml` with two services: `app` (FastAPI monolith) and `chromadb` (from Step 1)
- [ ] Mount `./data/documents` and `./data/chroma` as volumes
- [ ] Write `docker-compose.dev.yml` override for local development (hot reload, mounted source)
- [ ] Verify: `docker compose up` → upload a PDF → query it end-to-end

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

- [ ] Strip upload/management UI from `frontend/` query app (sidebar becomes scope-only)
- [ ] Create `frontend-ingestion/` as a new Vite/React/TypeScript project
- [ ] Implement full document management UI in `frontend-ingestion/`
- [ ] Both apps point to the same backend API base URL (configured via env var)
- [ ] Verify: upload a document in ingestion app → it appears in query app sidebar → query it end-to-end

---

**Step 3 — Extract Embedding Service (Hugging Face TEI)**

Tool: [Hugging Face Text Embeddings Inference](https://github.com/huggingface/text-embeddings-inference) — a purpose-built Docker container for serving embedding models, GPU-optimized with a simple REST API

TEI handles GPU batching and CUDA optimization. Both ingestion and query call it via HTTP — the embedder becomes a network call, not an in-process model load. Additional benefits: independent GPU scaling; clean swap point for `voyage-law-2` (just change the URL and model name); avoids loading a 1.5GB model in two separate processes.

- [ ] Add `embedding` service to `docker-compose.yml`: `ghcr.io/huggingface/text-embeddings-inference` with GPU passthrough and `BAAI/bge-m3`
- [ ] Implement `TEIEmbedder` in `app/ingestion/embedder.py` — HTTP client calling TEI's `/embed` endpoint
- [ ] Add `TEI_BASE_URL` to `app/config.py`; `embedding_provider: "tei"` selects it via the existing factory
- [ ] `HybridRetriever` already depends on the `BaseEmbedder` abstraction — no retrieval logic changes needed
- [ ] Verify: ingestion and retrieval produce identical embedding vectors vs. the previous local embedder

**Step 4 — Split Ingestion Service + Job Queue**

Tools: Celery, Redis

Ingestion is long-running (minutes per PDF), GPU-heavy, and has no real-time latency requirement — the right profile for a job queue worker. The query service is the user-facing, latency-sensitive half.

BM25 index handling: the BM25 pickle file cannot be shared across processes cleanly. The query service rebuilds its BM25 index from ChromaDB on startup — fast (seconds at this scale). Elasticsearch/OpenSearch is the upgrade path if BM25 rebuild becomes a bottleneck.

- [ ] Create `services/ingestion/` and `services/query/`; move code from `app/` following the monorepo structure above
- [ ] Extract `packages/shared/` with the Pydantic schemas from `app/models/schemas.py`
- [ ] Add Redis to `docker-compose.yml`; add Celery worker to the ingestion service
- [ ] Replace synchronous ingestion in `documents_api.py` with Celery task dispatch; return a `job_id` immediately
- [ ] Add `GET /api/documents/{job_id}/status` endpoint for polling ingestion progress
- [ ] Query service: rebuild BM25 index on startup by fetching all chunk texts from ChromaDB
- [ ] Verify: upload PDF → job queued → worker processes it → query service retrieves from ChromaDB → end-to-end answer

---

#### Phase 5C: Cloud Infrastructure

**Account & CLI Setup**
- [ ] Choose cloud provider (AWS or GCP) and create an account if needed
- [ ] Install and configure the CLI: `aws configure` (AWS) or `gcloud auth login` + `gcloud config set project` (GCP)
- [ ] Create a container registry for Docker images: AWS ECR or GCP Artifact Registry
- [ ] Create IAM roles / service accounts with least-privilege permissions:
  - ECS task role (or Cloud Run service account): read/write S3 or GCS, read Secrets Manager or Secret Manager
  - CI/CD role: push to ECR/Artifact Registry, deploy to ECS/Cloud Run
- [ ] Store all secrets (Anthropic API key, Voyage API key, DB credentials) in AWS Secrets Manager or GCP Secret Manager — never in environment files or Docker images
- [ ] Create a Sentry account (free tier) and note the project DSN
- [ ] Add required secrets to GitHub Actions repository settings: cloud credentials, Sentry DSN, API keys

**Compute**
- [ ] Provision ECS cluster (Fargate) or GCP Cloud Run project for the query service — stateless, scales to zero
- [ ] Configure ingestion as an ECS task or Cloud Run Job — GPU instance type, triggered on job queue messages
- [ ] Embedding service: ECS task with GPU; or swap to `voyage-law-2` API (eliminates GPU hosting cost entirely)

**Storage**
- [ ] Provision managed Postgres instance: AWS RDS or GCP Cloud SQL (enable `pgvector` extension on creation)
- [ ] Run schema migrations to create the vector and metadata tables (replaces ChromaDB)
- [ ] Create S3 bucket or GCS bucket for document storage; set bucket policy (private, accessible only by the app service account)
- [ ] Update `app/config.py` with `DATABASE_URL`, `DOCUMENT_BUCKET`, and related settings
- [ ] BM25 at scale (if needed): provision AWS OpenSearch Service — replaces the pickle file with a managed BM25 + vector search service

**Authentication**
- [ ] Implement JWT-based auth in FastAPI (`python-jose`): login endpoint, token validation middleware
- [ ] Protect all `/api/*` routes behind the auth middleware
- [ ] Consider Auth0 or AWS Cognito if multi-tenant SaaS becomes a goal (see "Future Productization Notes" in CLAUDE.md)

**CI/CD**
- [ ] Write `.github/workflows/test.yml`: on push → `uv run pytest`
- [ ] Write `.github/workflows/deploy.yml`: on push to `main` → build Docker image → push to ECR/Artifact Registry → deploy to ECS/Cloud Run
- [ ] Add separate workflow jobs per service once the Phase 5B monorepo split is done
- [ ] Verify the deploy pipeline end-to-end with a test push

**Monitoring**
- [ ] Add JSON log formatter to the Python `logging` config for cloud log aggregation (AWS CloudWatch Logs / GCP Cloud Logging)
- [ ] Wire `data/logs/usage.jsonl` cost tracking (built in `app/cost/`) to a cloud log sink or CloudWatch metric
- [ ] Configure Sentry SDK in the FastAPI app using the DSN from setup above; verify an error appears in the Sentry dashboard
- [ ] Set up a basic uptime check: AWS CloudWatch alarm or GCP Uptime Check on the `/health` endpoint

#### Key Learning Concepts:
- Incremental decomposition: containerize before splitting, split before distributing
- Shared state is the hardest part of microservices — externalize it first (ChromaDB server mode, then pgvector)
- Monorepo vs. polyrepo trade-offs for LLM-assisted development
- GPU resource isolation and model serving (HF TEI pattern)
- Async job queues for long-running ML workloads (Celery + Redis)
- Productionizing AI applications: cost, security, observability
- Security considerations for legal documents