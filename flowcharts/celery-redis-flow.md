# Celery + Redis: Ingestion Job Flow

Covers how a document upload travels from the API → Redis → worker → back to the frontend.

## Flow Chart

```mermaid
flowchart TD
    subgraph "Ingestion API (port 8001)"
        A[POST /api/documents/upload] --> B[Save file to disk]
        B --> C["ingest_document_task.delay\n— serialize args as JSON"]
        C --> D["Store job_meta in Redis\nkey: job_meta:job_id\nfilename + document_id + started_at"]
        D --> E["Return 202\nUploadAcceptedResponse\njob_id + document_id"]

        F["GET /api/documents/jobs/{job_id}"] --> G[AsyncResult job_id\nread Celery state from Redis]
        G --> H["_load_job_meta job_id\nread filename etc. from Redis"]
        H --> I{result.state?}
        I -->|PENDING + no meta| J[404 Not Found]
        I -->|PENDING| K[status: queued]
        I -->|STARTED| L[status: parsing]
        I -->|PROGRESS| M[status: from meta\nstage_label + progress/total]
        I -->|SUCCESS| N[status: complete]
        I -->|FAILURE| O[status: error]
    end

    subgraph "Redis"
        R1[("Broker\ntask queue\ncelery messages")]
        R2[("Backend\nresult store\nCelery state")]
        R3[("job_meta:job_id\nfilename, document_id\nstarted_at")]
    end

    subgraph "Celery Worker (separate process)"
        W1[Pop task from queue]
        W2["Lazy import heavy deps\nPGVectorStore, embedder\nIngestionService"]
        W3["on_progress callback\nself.update_state PROGRESS"]
        W4["ingest_document\nparse → chunk → embed\n→ entity extract → store"]
        W5[Write SUCCESS / FAILURE\nto Redis backend]

        W1 --> W2 --> W4
        W4 <-->|progress updates| W3
        W3 -->|write PROGRESS state| R2
        W4 --> W5
    end

    C -->|push task message| R1
    D --> R3
    R1 -->|consume| W1
    W5 --> R2
    G -->|read| R2
    H -->|read| R3

    subgraph "Frontend (polling every 2s)"
        FE[Upload file] --> FE2[Receive job_id]
        FE2 --> FE3["Poll GET /jobs/{job_id}"]
        FE3 --> FE4{complete?}
        FE4 -->|No — show stage + progress bar| FE3
        FE4 -->|Yes| FE5[Document available for query]
    end

    E --> FE2
    K & L & M & N & O --> FE3
```

## Key concepts

**Redis serves two roles simultaneously** — both `broker` and `backend` point to the same URL
(`ingestion/celery_app.py:40-44`):
- **Broker**: message queue — `.delay()` pushes a task message here; the worker pops it off
- **Backend**: result store — the worker writes PENDING/STARTED/PROGRESS/SUCCESS/FAILURE state here;
  the API reads it via `AsyncResult`

**Two separate Redis namespaces** — Celery owns its own internal state keys; the API separately
stores `job_meta:{job_id}` (`documents_api.py:93-108`) with filename and document_id, because
`AsyncResult` does not retain task kwargs.

**PROGRESS is the live channel** — the `on_progress` closure inside `ingest_document_task`
(`tasks.py:88-98`) calls `self.update_state(state="PROGRESS", meta={...})` at each pipeline
stage, which is what drives the frontend's stage label and progress bar.

**Workers are stateless** — each task creates fresh `PGVectorStore`, embedder, and
`IngestionService` instances (`tasks.py:83-86`). Workers are long-lived processes but share
no state between tasks.

**Heavy deps are lazy-imported** (`tasks.py:69-77`) — `torch`, `sentence-transformers`, etc.
are only imported when the task runs, keeping worker startup fast and preventing those deps
from loading in the API process.

## Celery state → frontend status mapping

| Celery state | UI status   | When                                      |
|--------------|-------------|-------------------------------------------|
| PENDING      | Queued      | Task in queue, not yet picked up          |
| STARTED      | Parsing     | Worker started, no PROGRESS update yet    |
| PROGRESS     | Active stage| `on_progress` callback fired              |
| SUCCESS      | Complete    | `ingest_document_task` returned           |
| FAILURE      | Error       | Unhandled exception propagated to Celery  |

Note: `PENDING` with no `job_meta` entry in Redis → 404 (job never existed).

## Relevant files

| File | Role |
|------|------|
| `ingestion/celery_app.py` | Celery app config (broker, backend, keepalive settings) |
| `ingestion/tasks.py` | `ingest_document_task` — the single ingestion task |
| `ingestion/api/documents_api.py` | Upload endpoint, job polling endpoint, Redis meta helpers |
| `shared/config.py` | `REDIS_URL` env var |
