# SIP Squirrel

A RAG-powered document analysis tool for environmental lawyers working with State Implementation Plans (SIPs) and related EPA documents. Upload SIP documents, EPA proposals, final rules, and response-to-comments documents, then query them with natural language to get precise answers with exact page-number citations.

## Prerequisites

- [uv](https://docs.astral.sh/uv/getting-started/installation/) — Python package manager
- [Node.js](https://nodejs.org/) (v18+) — for the React frontends
- [Docker](https://www.docker.com/) — for local Redis and PostgreSQL
- An [Anthropic API key](https://console.anthropic.com/)
- A [Voyage AI API key](https://www.voyageai.com/) — for embeddings and reranking

## Local development setup

There are two ways to run the backend locally: **Docker Compose** (simpler, all-in-one) or **manual setup** (more control, useful for active backend development).

---

### Option A: Docker Compose (recommended)

Runs all services — PostgreSQL, Redis, query API, ingestion API, and Celery worker — in a single command.

**Prerequisites:** [Docker Desktop](https://www.docker.com/products/docker-desktop/) must be installed and running.

```bash
# 1. Configure environment
cp .env.example .env
# Fill in ANTHROPIC_API_KEY, VOYAGE_API_KEY (DATABASE_URL and REDIS_URL are pre-set for Docker)

# 2. Build and start all backend services
# (docker-compose.dev.yml is an override — both files are required)
docker compose -f docker-compose.yml -f docker-compose.dev.yml up --build
```

Services will be available at:
- Query API: http://localhost:8000
- Ingestion API: http://localhost:8001

Then start the frontends separately (steps 8–9 below), or skip them if you only need the APIs.

To stop: `Ctrl+C`, then `docker compose -f docker-compose.dev.yml down`.

---

### Option B: Manual setup

### 1. Configure environment

```bash
cp .env.example .env
```

Edit `.env` and fill in at minimum:

```
ANTHROPIC_API_KEY=sk-ant-...
VOYAGE_API_KEY=pa-...
DATABASE_URL=postgresql://postgres:postgres@localhost:5432/sip
```

### 2. Install Python dependencies

```bash
uv sync
```

### 3. Install frontend dependencies

```bash
cd query/frontend && npm install && cd ../..
cd ingestion/frontend && npm install && cd ../..
```

### 4. Start infrastructure (Redis + PostgreSQL)

```bash
# Redis — Celery broker and job result backend
docker run -d --name sip-redis -p 6379:6379 redis:7-alpine

# PostgreSQL with pgvector — vector store and document registry
docker run -d --name sip-postgres \
  -e POSTGRES_PASSWORD=postgres \
  -e POSTGRES_DB=sip \
  -p 5432:5432 \
  pgvector/pgvector:pg16
```

The database schema is created automatically on first startup — no manual migration needed.

To stop and remove these containers when you're done:
```bash
docker rm -f sip-redis sip-postgres
```

### 5. Start the query backend (terminal 1)

```bash
uv run uvicorn query.main:app --reload --port 8000
```

Query API at http://localhost:8000. Interactive docs at http://localhost:8000/docs.

### 6. Start the ingestion backend (terminal 2)

```bash
uv run uvicorn ingestion.main:app --reload --port 8001
```

Ingestion API at http://localhost:8001. Interactive docs at http://localhost:8001/docs.

### 7. Start the Celery worker (terminal 3)

The worker handles the PDF ingestion pipeline in the background. Required for document uploads.

```bash
uv run celery -A ingestion.celery_app worker --loglevel=info
```

> **Windows:** Celery's default `prefork` pool uses POSIX semaphores that don't work on Windows. Use `--pool=solo` instead:
> ```bash
> uv run celery -A ingestion.celery_app worker --loglevel=info --pool=solo
> ```
> Tasks run sequentially in a single process. This is fine for local development.

### 8. Start the query frontend (terminal 4)

```bash
cd query/frontend && npm run dev
```

Research assistant UI at http://localhost:5173.

### 9. Start the ingestion frontend (terminal 5)

```bash
cd ingestion/frontend && npm run dev
```

Document manager UI at http://localhost:5174.

---

## Database migrations

Schema changes are managed with [Alembic](https://alembic.sqlalchemy.org/). Migrations run automatically at app startup — no manual step needed in normal development.

```bash
# Apply all pending migrations manually (also runs automatically at startup)
uv run alembic upgrade head

# Check current migration state
uv run alembic current

# Create a new migration after changing shared/db/schema.sql
uv run alembic revision -m "add summary column to documents"
# Then fill in the upgrade() / downgrade() functions in the generated file under alembic/versions/
```

> **Every PR that changes the database schema must include an Alembic migration.**
> Add the migration in
> the same commit as the schema change.

---

## Running tests

```bash
uv run pytest
```

Tests that require a database connection (vector store, retrieval, ingestion) read `DATABASE_TEST_URL` from the environment and skip gracefully when it is not set.

To run the full suite including database tests:

```bash
DATABASE_TEST_URL=postgresql://postgres:postgres@localhost:5432/sip_test uv run pytest
```

---

## Project structure

```
query/               # FastAPI backend — retrieval, LLM, agent, REST API
├── main.py
├── api/             # Route handlers
├── query_service.py
├── agent_service.py
├── retriever.py
├── reranker.py
├── prompts/         # System prompt + agent prompt text files
├── domain/          # Environmental law glossary and query templates
└── frontend/        # Query app React UI (port 5173)

ingestion/           # Ingestion service — document/bundle management API + Celery worker
├── main.py          # FastAPI entry point (port 8001)
├── api/             # Route handlers (documents, bundles, auth)
├── celery_app.py
├── tasks.py
├── ingestion_service.py
├── pdf_parser.py
├── chunker.py
├── entity_extractor.py
├── domain/          # Entity taxonomy and SIP structure hints
└── frontend/        # Document manager React UI (port 5174)

shared/              # Code used by both query and ingestion
├── config.py        # All configuration settings (env vars)
├── models/          # Pydantic schemas
├── db/              # PostgreSQL + pgvector store, document and bundle registry
├── embedder/        # VoyageEmbedder (voyage-law-2 API)
└── cost/            # LLM cost tracking

scripts/
└── aws/
    ├── set_env.sh       # Update ECS environment variables without a new build
    ├── setup_compute.sh # Provision ECS, RDS, Redis, EFS, ALB (run once)
    └── setup_foundation.sh # Provision ECR, IAM, Secrets Manager (run once)

tests/               # pytest test suite
data/
├── documents/       # Uploaded PDFs (gitignored)
└── domain/          # Shared domain YAML files (glossary, entity taxonomy)
```

---

## Deployed infrastructure

| Component | URL / identifier |
|-----------|-----------------|
| Query app | https://sipsquirrel.canopyhub.ai |
| Ingestion app | https://ingester.canopyhub.ai |
| API (ALB) | http://sip-alb-43162014.us-east-1.elb.amazonaws.com |
| ECS cluster | sip-cluster (us-east-1) |
| RDS | sip-postgres.colsi2g2m4z0.us-east-1.rds.amazonaws.com |
| Redis | sip-redis.prexfs.0001.use1.cache.amazonaws.com |

**ECS services:** `sip-query` (port 8000), `sip-ingestion` (port 8001), `sip-worker` (Celery, no port).

To view the current environment variables on a deployed service:

```bash
# Query service
aws ecs describe-task-definition --task-definition sip-query \
  --query 'taskDefinition.containerDefinitions[0].environment' --output table

# Ingestion service
aws ecs describe-task-definition --task-definition sip-ingestion \
  --query 'taskDefinition.containerDefinitions[0].environment' --output table

# Worker service
aws ecs describe-task-definition --task-definition sip-worker \
  --query 'taskDefinition.containerDefinitions[0].environment' --output table
```

Note: secrets (`ANTHROPIC_API_KEY`, `VOYAGE_API_KEY`, `DATABASE_URL`) are managed in AWS Secrets Manager and won't appear here.

To update an environment variable on a deployed service without a full redeploy:

```bash
./scripts/aws/set_env.sh query SHOW_COST=true SHOW_COST_IN_UI=true
./scripts/aws/set_env.sh ingestion RETRIEVAL_RANK_LOG_SINK=stdout
./scripts/aws/set_env.sh worker ENTITY_EXTRACTION_ENABLED=false
./scripts/aws/set_env.sh all LOG_LEVEL=DEBUG --wait
```

---

## Database access for collaborators

The RDS database is in a private subnet and is accessed via a bastion EC2 host using an SSH tunnel. Each collaborator gets their own SSH key — access can be granted or revoked individually.

**Bastion host:** `44.203.230.126` (instance `i-024ad9b1c477cdfef`, `sip-bastion-sg`)
**RDS host:** `sip-postgres.colsi2g2m4z0.us-east-1.rds.amazonaws.com:5432`
**Database:** `sip_analyzer`

### Granting access to a new collaborator

**Collaborator steps:**

1. Generate an SSH key pair (skip if you already have one):
   ```bash
   ssh-keygen -t ed25519 -C "your-email@example.com"
   # Key saved to ~/.ssh/id_ed25519 and ~/.ssh/id_ed25519.pub
   ```
2. Send the contents of `~/.ssh/id_ed25519.pub` to the project owner.

**Project owner steps:**

1. Get the collaborator's public IP:
   ```bash
   # Ask them to visit https://checkip.amazonaws.com
   ```
2. Allow their IP on the bastion security group:
   ```bash
   aws ec2 authorize-security-group-ingress --group-id sg-07b85243532f037e5 --protocol tcp --port 22 --cidr <THEIR-IP>/32
   ```
3. SSH into the bastion and add their public key:
   ```bash
   ssh -i ~/.ssh/sip-bastion-key.pem ec2-user@44.203.230.126
   echo "<their-public-key>" >> ~/.ssh/authorized_keys
   ```

### Revoking access

SSH into the bastion and remove their public key from `~/.ssh/authorized_keys`, then remove their IP from the bastion security group:

```bash
aws ec2 revoke-security-group-ingress --group-id sg-07b85243532f037e5 --protocol tcp --port 22 --cidr <THEIR-IP>/32
```

### Connecting via PyCharm

1. Open the Database tool window → add a PostgreSQL data source
2. **General tab:**
   | Field | Value |
   |-------|-------|
   | Host | `sip-postgres.colsi2g2m4z0.us-east-1.rds.amazonaws.com` |
   | Port | `5432` |
   | Database | `sip_analyzer` |
   | User | `sipapp` |
   | Password | *(get from project owner)* |
3. **SSH/SSL tab:** check **Use SSH tunnel**
   | Field | Value |
   |-------|-------|
   | Host | `44.203.230.126` |
   | Port | `22` |
   | Username | `ec2-user` |
   | Auth type | Key pair |
   | Private key | `~/.ssh/id_ed25519` (your own key, once added by project owner) |
4. Click **Test Connection**.

---

## Key documents

- `PROJECT_PLAN.md` — full architecture and phased implementation plan
- `CLAUDE.md` — development conventions and design decisions
- `BUGS.md` — bug log with root causes and fixes
