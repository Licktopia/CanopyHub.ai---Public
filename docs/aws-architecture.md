# AWS Architecture

How the SIP Document Analyzer is deployed on AWS, and how a request flows through the system.

## Infrastructure Diagram

```mermaid
flowchart TD
    %% ── External actors ──────────────────────────────────────────────
    USER["Lawyer / User\n(browser)"]
    GH["GitHub\nmain branch push"]

    %% ── Vercel (frontends) ───────────────────────────────────────────
    subgraph Vercel["Vercel (CDN)"]
        LFE["Landing Page\ncanopyhub.ai\naccounts/frontend/"]
        QFE["Query Frontend\nReact + Vite\nport 5173 in dev"]
        IFE["Ingestion Frontend\nReact + Vite\nport 5174 in dev"]
    end

    %% ── AWS ──────────────────────────────────────────────────────────
    subgraph AWS["AWS (us-east-1)"]

        subgraph CI["CI / CD — GitHub Actions"]
            direction LR
            GA_Q["deploy-query.yml\nbuild → ECR push → ECS deploy\n+ Vercel deploy"]
            GA_I["deploy-ingestion.yml\nbuild → ECR push → ECS deploy\n+ Vercel deploy"]
        end

        COGNITO["Amazon Cognito\nUser Pool: canopyhub-users\nOAuth 2.0 / OIDC\nJWKS endpoint"]

        subgraph ECR["ECR (Elastic Container Registry)"]
            ECR_Q["sip-analyzer\n(query image)"]
            ECR_I["sip-ingestion\n(ingestion image)"]
            ECR_W["sip-worker\n(Celery worker image)"]
            ECR_A["sip-accounts\n(accounts image)"]
        end

        subgraph ECS["ECS Cluster: sip-cluster (Fargate)"]
            SVC_Q["sip-query-service\nTask: sip-query\nFastAPI port 8000\nHybridRetriever + AgentService"]
            SVC_I["sip-ingestion-service\nTask: sip-ingestion\nFastAPI port 8001\nUpload API + job management"]
            SVC_W["sip-worker-service\nTask: sip-worker\nCelery worker\nIngestionService pipeline"]
            SVC_A["sip-accounts-service\nTask: sip-accounts\nFastAPI port 8002\nUser management"]
        end

        ALB["Application Load Balancer\n/api/documents* + /api/bundles* → ingestion\n/api/me* + /api/users* → accounts\neverything else → query"]

        subgraph Data["Managed Data Stores (private subnet)"]
            RDS["Amazon RDS\nPostgreSQL + pgvector\nTables: chunks, documents, bundles, feedback\nFTS: tsvector / GIN index"]
            REDIS["Amazon ElastiCache\nRedis\nCelery broker + result backend"]
            S3["S3 (optional)\nUploaded files\n(or EFS volume for local dev)"]
        end

        BASTION["EC2 Bastion Host\ni-024ad9b1c477cdfef\nec2-user@44.203.230.126\nStopped when not in use\nAccess via SSH key per collaborator"]

    end

    %% ── External APIs ────────────────────────────────────────────────
    subgraph ExternalAPIs["External APIs"]
        ANTHROPIC["Anthropic API\nClaude Haiku (light tasks)\nClaude Sonnet (synthesis)"]
        VOYAGE["Voyage AI API\nvoyage-law-2 embeddings\nrerank-2.5 reranker"]
    end

    %% ── Request flows ────────────────────────────────────────────────
    USER -- "HTTPS" --> LFE
    USER -- "HTTPS" --> QFE
    USER -- "HTTPS" --> IFE
    LFE -- "REST\napi calls" --> ALB
    QFE -- "REST / SSE\napi calls" --> ALB
    IFE -- "REST / SSE\napi calls" --> ALB
    ALB -- "/api/query\n/api/agent\n/api/token\n/api/feedback" --> SVC_Q
    ALB -- "/api/documents*\n/api/bundles*" --> SVC_I
    ALB -- "/api/me*\n/api/users*" --> SVC_A

    %% ── Auth flows (Cognito) ───────────────────────────────────────
    LFE -- "login / signup\n(Hosted UI or SDK)" --> COGNITO
    QFE -- "session check\n(token refresh)" --> COGNITO
    IFE -- "session check\n(token refresh)" --> COGNITO
    SVC_Q -- "JWKS\ntoken validation" --> COGNITO
    SVC_I -- "JWKS\ntoken validation" --> COGNITO
    SVC_A -- "JWKS\ntoken validation" --> COGNITO

    DEV["Developer / DBA\n(local machine)"]
    DEV -- "SSH tunnel\n(per-IP SG rule\n+ PEM key)" --> BASTION
    BASTION -- "private subnet\nPostgreSQL port 5432" --> RDS

    SVC_Q -- "vector + FTS search\ncitation lookups" --> RDS
    SVC_I -- "register docs\nstore quality signals" --> RDS
    SVC_W -- "add_chunks\nstore entities" --> RDS
    SVC_A -- "user profiles\ntenancy data" --> RDS

    SVC_I -- "enqueue job\n(ingest_document_task)" --> REDIS
    REDIS -- "dequeue job" --> SVC_W
    SVC_I -- "poll job status\n(Celery AsyncResult)" --> REDIS

    SVC_W -- "uploaded file" --> S3
    SVC_I -- "uploaded file" --> S3

    SVC_Q -- "LLM calls\n(query + agent synthesis)" --> ANTHROPIC
    SVC_W -- "entity extraction\nTOC/abbrev extraction\nvision pipeline" --> ANTHROPIC
    SVC_Q -- "embed query\nrerank results" --> VOYAGE
    SVC_W -- "embed chunks\n(voyage-law-2)" --> VOYAGE

    %% ── CI/CD flows ──────────────────────────────────────────────────
    GH -- "push to main\nquery/** or shared/**" --> GA_Q
    GH -- "push to main\ningestion/** or shared/**" --> GA_I
    GA_Q -- "push image\n(OIDC auth)" --> ECR_Q
    GA_I -- "push images\n(OIDC auth)" --> ECR_I & ECR_W
    ECR_Q -- "pull on deploy" --> SVC_Q
    ECR_I -- "pull on deploy" --> SVC_I
    ECR_W -- "pull on deploy" --> SVC_W
    ECR_A -- "pull on deploy" --> SVC_A
    GA_Q -- "vercel --prod\n(after ECS stable)" --> QFE
    GA_I -- "vercel --prod\n(after ECS stable)" --> IFE
```

## Request Flow — Query (happy path)

```mermaid
sequenceDiagram
    participant B as Browser
    participant V as Vercel (Query Frontend)
    participant ALB as Load Balancer
    participant Q as ECS: sip-query-service
    participant DB as RDS (PostgreSQL)
    participant AI as Anthropic API
    participant VY as Voyage AI

    B->>V: Load app (static HTML/JS/CSS)
    V-->>B: Bundled React app

    B->>ALB: POST /api/token  {password}
    ALB->>Q: forward
    Q-->>B: JWT (24h)

    B->>ALB: POST /api/agent?stream=true  {query, bundle_id, tier}
    ALB->>Q: forward (SSE connection)

    Q->>VY: embed query (voyage-law-2, input_type=query)
    VY-->>Q: query vector

    loop Agent tool-calling loop (up to N turns per tier)
        Q->>DB: vector search (pgvector cosine, top 50)
        Q->>DB: FTS search (ts_rank_cd, top 50)
        DB-->>Q: candidates
        Q->>VY: rerank-2.5 (top 50 → top 15)
        VY-->>Q: reranked excerpts
        Q->>AI: Claude tool call (Haiku routing, Sonnet synthesis)
        AI-->>Q: tool result / finish_research
    end

    Q-->>B: SSE stream (thinking events → source events → answer chunks)
```

## Request Flow — Document Upload (happy path)

```mermaid
sequenceDiagram
    participant B as Browser
    participant ALB as Load Balancer
    participant I as ECS: sip-ingestion-service
    participant RD as Redis (ElastiCache)
    participant W as ECS: sip-worker-service
    participant DB as RDS (PostgreSQL)
    participant AI as Anthropic API
    participant VY as Voyage AI

    B->>ALB: POST /api/documents/upload  (multipart, .pdf or .xlsx)
    ALB->>I: forward
    I->>DB: register_document (pending)
    I->>RD: enqueue ingest_document_task(document_id, file_path)
    I-->>B: 202 Accepted  {job_id}

    loop Poll every 2s
        B->>ALB: GET /api/documents/jobs/{job_id}
        ALB->>I: forward
        I->>RD: AsyncResult(job_id).state + meta
        RD-->>I: PROGRESS {step, total}
        I-->>B: {state: "PROGRESS", step: 2, total: 7}
    end

    W->>W: Parse (PDFParser / ExcelParser)
    W->>AI: TOC + abbreviation extraction (Haiku)
    W->>W: Chunk (section-aware, ~600 tokens)
    W->>AI: Figure + table vision (Haiku, PDF only)
    W->>AI: Entity extraction (Haiku, 10 chunks/call)
    W->>VY: Embed chunks (voyage-law-2, input_type=document)
    W->>DB: add_chunks (batches of 500) + store_entity_index

    RD-->>I: SUCCESS {document_id}
    I-->>B: {state: "SUCCESS", document_id: "..."}
```

## CI/CD Pipeline

```mermaid
flowchart LR
    PUSH["git push\nto main"] --> VER["version-check\nPyPI semver bump\nrequired"]
    PUSH --> TEST["pytest\n(not slow)\nall 870+ tests"]

    VER & TEST --> DQ["deploy-query.yml\nif query/** or shared/** changed"]
    VER & TEST --> DI["deploy-ingestion.yml\nif ingestion/** or shared/** changed"]

    DQ --> DETECT_Q["Detect changed paths\n(dorny/paths-filter)"]
    DETECT_Q -->|backend changed| BUILD_Q["docker build\nDockerfile.query\n--platform linux/amd64"]
    BUILD_Q --> PUSH_Q["docker push\nsip-analyzer:sha → ECR"]
    PUSH_Q --> DEPLOY_Q["ECS update task def\nsip-query-service\nwait-for-stability"]
    DETECT_Q -->|frontend changed| VERCEL_Q["vercel --prod\n(after ECS stable)"]
    DEPLOY_Q --> VERCEL_Q

    DI --> DETECT_I["Detect changed paths"]
    DETECT_I -->|backend changed| BUILD_I["docker build\nDockerfile.ingestion\nDockerfile.worker"]
    BUILD_I --> PUSH_I["docker push\nsip-ingestion:sha\nsip-worker:sha → ECR"]
    PUSH_I --> DEPLOY_IS["ECS update\nsip-ingestion-service"]
    PUSH_I --> DEPLOY_W["ECS update\nsip-worker-service"]
    DETECT_I -->|frontend changed| VERCEL_I["vercel --prod\n(after ECS stable)"]
    DEPLOY_IS & DEPLOY_W --> VERCEL_I

    style PUSH fill:#2d2d2d,color:#fff
    style DEPLOY_Q fill:#1a6b3a,color:#fff
    style DEPLOY_IS fill:#1a6b3a,color:#fff
    style DEPLOY_W fill:#1a6b3a,color:#fff
    style VERCEL_Q fill:#0070f3,color:#fff
    style VERCEL_I fill:#0070f3,color:#fff
```

## Key AWS Resources

| Resource | Type | Purpose |
|---|---|---|
| `canopyhub-users` | Cognito User Pool | OAuth 2.0 / OIDC authentication; JWKS endpoint for token validation |
| `sip-cluster` | ECS Cluster (Fargate) | Runs all 4 services |
| `sip-query-service` | ECS Service | Query API (FastAPI, port 8000) |
| `sip-ingestion-service` | ECS Service | Ingestion API (FastAPI, port 8001) |
| `sip-accounts-service` | ECS Service | Accounts API (FastAPI, port 8002) |
| `sip-worker-service` | ECS Service | Celery worker (ingestion pipeline) |
| `sip-analyzer` | ECR Repository | Query service Docker image |
| `sip-ingestion` | ECR Repository | Ingestion service Docker image |
| `sip-worker` | ECR Repository | Celery worker Docker image |
| `sip-accounts` | ECR Repository | Accounts service Docker image |
| ALB | Application Load Balancer | Routes `/api/documents*` + `/api/bundles*` → ingestion; `/api/me*` + `/api/users*` → accounts; all else → query |
| RDS | PostgreSQL (+ pgvector) | Chunks, documents, bundles, feedback, FTS |
| ElastiCache | Redis | Celery broker + AsyncResult backend |
| IAM Role | `sip-github-actions-role` | OIDC trust for GitHub Actions (ECR push + ECS deploy) |
| EC2 Bastion | `i-024ad9b1c477cdfef` | SSH tunnel into private subnet for direct DB access; stopped when not in use |

## Relevant files

| File | Role |
|---|---|
| `.github/workflows/deploy-query.yml` | Query service CI/CD pipeline |
| `.github/workflows/deploy-ingestion.yml` | Ingestion service + worker CI/CD pipeline |
| `.github/workflows/test.yml` | Test + version-check gates |
| `Dockerfile.query` | Query service container build |
| `Dockerfile.ingestion` | Ingestion service container build |
| `Dockerfile.worker` | Celery worker container build |
| `Dockerfile.accounts` | Accounts service container build |
| `docker-compose.yml` | Production compose (local mirror of ECS layout) |
| `docker-compose.dev.yml` | Dev overrides (hot-reload, volume mounts) |
