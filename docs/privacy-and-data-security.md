# Privacy & Data Security

How user data is stored, protected, and deleted in the SIP Document Analyzer.

## Data Classification

| Category | Examples | Where stored | Sensitivity |
|----------|----------|-------------|-------------|
| **User identity** | Email, name, Cognito sub | `users` table | PII |
| **Account metadata** | Account name, membership | `accounts`, `account_users` tables | Low |
| **Query content** | User questions about SIP documents | `feedback` table (now), `conversations` table (future) | High — may contain legal strategy |
| **Response content** | LLM-generated answers with citations | `feedback` table (now), `conversations` table (future) | High — reflects what was asked |
| **Document content** | Uploaded SIP PDFs, EPA documents | `chunks` table, `data/documents/` filesystem | High — regulatory filings |
| **Usage metadata** | Timestamps, model used, cost, tier | `feedback`, `usage.jsonl` | Low |

## Protection Layers

```mermaid
flowchart TD
    subgraph Layer1["Layer 1: Network"]
        TLS["TLS in Transit\nAll connections encrypted\nRDS enforces SSL"]
        VPC["VPC Isolation\nRDS in private subnet\nNo public endpoint"]
        SG["Security Groups\nDB only accepts connections\nfrom ECS tasks"]
    end

    subgraph Layer2["Layer 2: Storage"]
        RDS_ENC["RDS Encryption at Rest\nAES-256 via AWS KMS\nCovers all tables, indexes,\nsnapshots, backups"]
        EFS_ENC["EFS Encryption\nUploaded documents\nencrypted at rest"]
    end

    subgraph Layer3["Layer 3: Access Control"]
        IAM["IAM Roles\nECS task roles scoped\nto specific resources"]
        SM["Secrets Manager\nDB credentials rotated\nand injected at runtime"]
        COGNITO["Cognito JWT\nRS256 signed tokens\nNo stored passwords"]
        RBAC["Role-Based Access\nis_document_manager flag\ngates ingestion UI"]
    end

    subgraph Layer4["Layer 4: Application"]
        SOFT["Soft-Delete\nusers.deleted_at column\nAuth rejects deleted users"]
        ORPHAN["Feedback Orphaning\nON DELETE SET NULL\nUnlinks user from feedback"]
        FILTER["Query Filtering\nWHERE deleted_at IS NULL\non all user lookups"]
    end

    subgraph Future["Future: Application-Level Encryption"]
        KMS["Per-Account KMS Keys\nEncrypt conversation content\nbefore writing to DB"]
    end

    Layer1 --> Layer2 --> Layer3 --> Layer4
    Layer4 -.->|"If compliance\nrequired"| Future

    style Future stroke-dasharray: 5 5
```

## Authentication Flow

```mermaid
sequenceDiagram
    participant U as User (Browser)
    participant C as Cognito
    participant B as Backend (any service)
    participant DB as PostgreSQL

    U->>C: Sign in (email/password or Google OAuth)
    C->>C: Validate credentials, MFA if enabled
    C->>U: RS256 JWT (access token, 1hr)

    U->>B: API request + Bearer token
    B->>B: Decode JWT header, get kid
    B->>B: Verify RS256 signature (cached JWKS)
    B->>B: Check: issuer, exp, token_use, client_id

    B->>DB: SELECT user by cognito_sub WHERE deleted_at IS NULL
    alt New user
        DB->>B: Not found
        B->>DB: INSERT user + account + account_users
    else Existing user
        DB->>B: User record
        B->>DB: UPDATE last_login
    end

    B->>B: Build CurrentUser (user_id, account_id, is_document_manager, ...)
    B->>U: API response
```

## What We Store Per User

| Table | Columns linked to user | Deletion behavior |
|-------|----------------------|-------------------|
| `users` | email, name, cognito_sub, is_document_manager, tutorial_completed | Soft-delete (`deleted_at` set) |
| `accounts` | name | Cascade from account_users |
| `account_users` | user_id, account_id, role | `ON DELETE CASCADE` from users |
| `feedback` | user_id (nullable FK) | `ON DELETE SET NULL` — feedback preserved, user link removed |
| `conversations` (future) | user_id | `ON DELETE CASCADE` — conversations deleted with user |

## User Deletion Flow

```mermaid
flowchart LR
    REQ["User requests\naccount deletion"] --> SOFT["Set deleted_at\non users row"]
    SOFT --> AUTH["Auth layer rejects\nlogin attempts\n(deleted_at IS NULL check)"]
    SOFT --> API["GET /api/me\nreturns 404"]
    SOFT --> GRACE["Grace period\n(e.g. 30 days)"]
    GRACE --> HARD["Hard-delete:\nDELETE FROM users\nWHERE deleted_at < now() - 30d"]
    HARD --> CASCADE["account_users:\nCASCADE deleted"]
    HARD --> ORPHAN["feedback.user_id:\nset to NULL"]
    HARD --> CONV["conversations:\nCASCADE deleted\n(future)"]
```

## Sensitive Data Access Matrix

Who can see what with each level of access:

| Access level | User identity (PII) | Query/response content | Documents |
|-------------|-------------------|----------------------|-----------|
| **User (via app)** | Own profile only | Own feedback/conversations only (future) | Scoped by account (future) |
| **DB credentials (Secrets Manager)** | All users | All feedback content | All chunks |
| **RDS snapshot access** | Encrypted at rest | Encrypted at rest | Encrypted at rest |
| **Physical disk access** | Encrypted (AES-256) | Encrypted (AES-256) | Encrypted (AES-256) |

With application-level encryption (future), the "DB credentials" row would change to "Encrypted blobs" for query/response content.

## Logs

### Log Data Inventory

Every place a log is written, and what user-related data it contains:

| Sink | Where | What's logged | User-sensitive data |
|------|-------|--------------|---------------------|
| **ECS application logs** | CloudWatch (`/ecs/sip-{query,ingestion,accounts,worker}`) | Model, tier, turn counts, source counts, errors | First 120 chars of **blocked queries only** (guardrail path) — no query text on the normal path |
| **Uvicorn access logs** | CloudWatch (same log group, separate stream) | HTTP method, URL path, status code, latency | Document/bundle IDs appear as path params; POST body (query text) is **not** logged |
| **ALB access logs** | S3 (if enabled in ALB settings) | Client IP, request URL, ELB response codes, latency | Client IP addresses; POST body not logged |
| **`data/logs/usage.jsonl`** | ECS ephemeral disk (lost on task restart); optionally mirrored to CloudWatch via `CLOUDWATCH_COST_LOG_GROUP` | Per-LLM-call: timestamp, model, call_type, tokens, cost, document_id, **query_preview (first 200 chars)** | Partial query text, document_id |
| **`data/logs/retrieval_rank.jsonl`** | ECS ephemeral disk (lost on task restart); optionally stdout → CloudWatch via `RETRIEVAL_RANK_LOG_SINK=stdout` | Per-retrieved-excerpt: **query_preview (200 chars)**, **tool_query (500 chars)**, document_id, bundle_id, document_name, chunk_id, retrieval rank, cited | Partial query text, internal search strings, document names |
| **RDS PostgreSQL logs** | CloudWatch (via RDS log exports) | DDL, slow queries, errors | SQL parameters if `log_min_duration_statement` is set — could include document chunk content |

**What is never logged anywhere:** full query text, LLM response/answer content, user email/name, auth tokens, document content.

### Ephemeral vs Persistent Logs

The two local JSONL files (`usage.jsonl`, `retrieval_rank.jsonl`) are written to the ECS task's ephemeral filesystem. They are **lost when the task restarts** unless the ECS task definition mounts them to EFS.

Currently:
- `CLOUDWATCH_COST_LOG_GROUP` (env var) — if set, usage records are also sent to CloudWatch (persistent). If unset, usage data is ephemeral only.
- `RETRIEVAL_RANK_LOG_SINK=stdout` (env var) — routes retrieval rank records to CloudWatch instead of the ephemeral file.

### Log Retention Policy

| Log location | Current retention | Recommended action |
|-------------|-------------------|--------------------|
| CloudWatch `/ecs/*` application + access logs | Default (never expires) | Set a retention policy — 90 days is reasonable for operational logs |
| CloudWatch cost log group (`CLOUDWATCH_COST_LOG_GROUP`) | Default (never expires) | Set retention to match your cost analysis window (e.g. 1 year) |
| ALB access logs (S3) | Depends on S3 lifecycle rule | Add a lifecycle rule; 90 days is typical |
| RDS logs (CloudWatch) | 1–7 days (RDS default) | Acceptable as-is; raise only if needed for audit |
| ECS ephemeral JSONL files | Lost on task restart | Accept as ephemeral, or mount EFS if persistence is required |

### What to Do If a User Requests Data Deletion

Logs are the hardest part of a "right to erasure" request. For each sink:

- **CloudWatch app logs** — no user identity present; no action needed
- **CloudWatch cost/retrieval rank logs** — contain query previews (200 chars) and document_id, but no user identity. Cannot be individually targeted without user_id in the record. No action currently possible without user_id in the record.
- **ALB access logs (S3)** — contain client IP. Could be used to correlate, but no user identity. Standard practice: no action unless legally required.
- **RDS logs** — short-lived; rotate naturally within days.

**Gap:** Usage and retrieval rank log records do not include `user_id`. This means query previews in those logs cannot be attributed to or deleted for a specific user. Consider adding `user_id` to both log records if GDPR erasure compliance is required.

## Current Implementation Status

### Implemented

- [x] RDS encryption at rest (AES-256 via AWS KMS)
- [x] TLS for all database connections
- [x] VPC isolation — RDS in private subnet
- [x] Cognito authentication — no passwords stored in our system
- [x] RS256 JWT validation with JWKS caching
- [x] Role-based access control (`is_document_manager` flag)
- [x] Soft-delete on `users` table (`deleted_at` column)
- [x] `deleted_at IS NULL` filtering in auth layer and user service
- [x] Feedback orphaning on user deletion (`ON DELETE SET NULL`)
- [x] DB credentials in Secrets Manager with IAM-scoped access
- [x] Dual-mode auth for zero-downtime migration

### Pre-Launch Checklist

- [x] RDS encryption at rest enabled (migrated from `sip-postgres` to `sip-postgres-encrypted`, 2026-03-13)
- [ ] Verify DB credentials are in Secrets Manager with tight IAM scoping
- [ ] Review security group rules — DB should only accept ECS task connections
- [ ] Enable Cognito advanced security features (compromised credential detection)
- [ ] Test user deletion flow end-to-end
- [ ] Add privacy policy page to landing site

### Future: Application-Level Encryption

If a law firm client or compliance audit requires that database administrators cannot read query content:

**Approach:** Per-account KMS encryption of conversation content.

```
Write path:  plain text → service layer → KMS encrypt → encrypted blob → PostgreSQL
Read path:   PostgreSQL → encrypted blob → service layer → KMS decrypt → plain text
```

**Design:**
- One KMS key per `account_id` (not per user — account owner can access all org data)
- Encrypt/decrypt in the service layer before writing/reading
- Store encrypted blobs in existing TEXT columns — no schema migration needed
- Only conversation/feedback *content* is encrypted (query text, response text)
- Metadata stays unencrypted (timestamps, document_id, user_id, model, tier)

**What you keep:** Per-user conversation history, user's own search, deletion, all metadata queries.

**What you lose:** Cross-user content search, query pattern analytics, full-text search on feedback content, using real queries for eval test cases.

**When to implement:** When the first paying law firm sends a vendor security questionnaire asking "Can your staff read our queries?" and the answer needs to be "No."

**Effort:** Additive — service-layer changes only, no schema migration, no infrastructure changes. Estimated at 1-2 days of implementation.
