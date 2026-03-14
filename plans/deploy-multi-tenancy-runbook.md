# Deploy Runbook: Multi-Tenancy + Cognito Auth

**Branch:** `feat/multi-tenancy`
**Version:** 0.9.2 → 0.10.0
**Risk level:** HIGH — this is a coordinated deploy (auth system replacement, no fallback)

---

## What's Changing

| Component | Before | After |
|-----------|--------|-------|
| Auth | HS256 JWTs, shared `APP_PASSWORD` | RS256 Cognito JWTs, per-user identity |
| Login endpoints | `POST /api/auth/login` (both services) | DELETED — frontend uses Cognito Hosted UI / Amplify |
| User identity | None (all users = `"lawyer"`) | `users` + `accounts` + `account_users` tables |
| Services | 3 (query, ingestion, worker) | 4 (+ accounts service on port 8002) |
| Frontends | 2 (query, ingestion) | 3 (+ accounts/landing page) |
| Ingestion write access | Any authenticated user | `is_document_manager = true` only |
| Ingestion read access | Any authenticated user | Any authenticated user (unchanged) |

---

## Pre-Deploy Checklist (do these BEFORE merging)

### 1. AWS Cognito Setup

**Strategy: separate pools for dev and prod.** The existing `canopyhub-users` pool (`us-east-1_yZs08pl7h`) is used for local development. Create a new pool for production so test accounts can't access prod and MFA/password policies can differ.

- [x] **Dev pool exists:** `us-east-1_yZs08pl7h` (canopyhub-users) — 3 app clients already configured
- [ ] **Create PRODUCTION Cognito User Pool** (`canopyhub-users-prod` or similar)
  - Region: `us-east-1`
  - Sign-in: email as username alias
  - Required attributes: `email`, `name`
  - Password policy: 8+ chars, upper + lower + number + symbol
  - Email verification: enabled
  - MFA: **Required** (TOTP) — enforces authenticator app at every login
- [ ] **Create 3 App Clients** (same structure as dev pool):
  - `canopyhub-landing-prod` — for canopyhub.ai landing page
  - `canopyhub-sipsquirrel-prod` — for sipsquirrel.canopyhub.ai
  - `canopyhub-ingester-prod` — for ingester.canopyhub.ai
  - Auth flow: `USER_PASSWORD_AUTH` (used by Amplify)
  - No client secret (public client for SPA)
- [ ] **Record these values:**
  - User Pool ID: `us-east-1_XXXXXXXXX`
  - App Client ID(s): comma-separated list
  - Region: `us-east-1`

### 2. IAM Permissions

- [x] **Added `cognito-idp:AdminGetUser` to `sip-ecs-task-role`** (inline policy: `sip-cognito-admin-get-user`)
  - This is used by `shared/auth.py` to fetch email/name during user provisioning
  - Without it: users get provisioned with Cognito sub UUID as email (graceful degradation, not a crash)
  - Resource: `arn:aws:cognito-idp:us-east-1:214908667746:userpool/us-east-1_yZs08pl7h`

### 3. ECS Task Definitions

- [x] **Updated ALL existing task definitions** with Cognito env vars + removed `APP_PASSWORD`/`SECRET_KEY`:
  - `sip-query:96` — Cognito vars added, old auth vars removed
  - `sip-ingestion:44` — Cognito vars added, old auth vars removed
  - `sip-worker:78` — Cognito vars added, old auth vars removed
- [x] **Created `sip-accounts:1`** task definition
  - Image: `214908667746.dkr.ecr.us-east-1.amazonaws.com/sip-accounts:latest`
  - Port: 8002, CPU: 256, Memory: 512
  - Env: Cognito vars + DATABASE_URL (from Secrets Manager)
  - Health check: `curl -f http://localhost:8002/health`
- [x] **Created ECR repo:** `sip-accounts`
- [x] **Created CloudWatch log group:** `/ecs/sip-accounts`

### 4. ALB Routing

- [x] **Created target group** `sip-accounts-tg` (port 8002, health check `/health`)
  - ARN: `arn:aws:elasticloadbalancing:us-east-1:214908667746:targetgroup/sip-accounts-tg/3323ea6cbbef6794`
- [x] **Added ALB listener rules:**
  - Priority 5: `/api/me*` → `sip-accounts-tg`
  - Priority 6: `/api/users*` → `sip-accounts-tg`
- [x] **Existing rules verified:**
  - Priority 10: `/api/documents*` → `sip-ingestion-tg`
  - Priority 20: `/api/bundles*` → `sip-ingestion-tg`
  - Default → `sip-query-tg`

### 5. ECS Service

- [x] **Created `sip-accounts-service`** (desired count: 1, Fargate, same VPC/subnets/SG as other services)
  - Note: service will fail health checks until first Docker image is pushed on merge

### 6. Vercel (Frontend Hosting)

- [ ] **Create Vercel project for accounts frontend** (landing page + auth flows)
  - Root directory: `accounts/frontend`
  - Framework: Vite
  - Build command: `npm run build`
  - Output directory: `dist`
  - Environment variables:
    ```
    VITE_COGNITO_USER_POOL_ID=us-east-1_XXXXXXXXX
    VITE_COGNITO_APP_CLIENT_ID=XXXXXXXXX
    VITE_COGNITO_REGION=us-east-1
    VITE_SIPSQUIRREL_URL=https://your-query-app-domain.com
    VITE_INGESTION_URL=https://your-ingestion-app-domain.com
    ```
- [ ] **Update existing Vercel projects** (query + ingestion frontends) with Cognito env vars:
  ```
  VITE_COGNITO_USER_POOL_ID=us-east-1_XXXXXXXXX
  VITE_COGNITO_APP_CLIENT_ID=XXXXXXXXX
  VITE_COGNITO_REGION=us-east-1
  ```
- [ ] **Add `VERCEL_ACCOUNTS_PROJECT_ID`** to GitHub repo secrets (for `deploy-accounts.yml`)

### 7. Verify Migration Chain

```bash
# Locally — confirm single head
uv run alembic heads
# Expected: c3d4e5f6a7b8 (head)

# Confirm down_revision matches current prod
uv run alembic history
# c3d4e5f6a7b8 -> b2c3d4e5f6a7 (should be current prod head)
```

- [x] Single head confirmed: `c3d4e5f6a7b8 (head)`

### 8. Run Tests

```bash
uv run pytest -m "not slow" -v
# All 868+ tests must pass
```

- [x] 868 passed, 98 skipped, 0 failed (2026-03-14)

---

## Deploy Sequence

**Order matters.** Follow this sequence to avoid downtime or broken auth.

### Step 1: Infrastructure (AWS Console / Terraform)

1. Create Cognito User Pool + App Client (if not done)
2. Update IAM task role with `cognito-idp:AdminGetUser`
3. Update ECS task definitions with Cognito env vars
4. Create `sip-accounts` task definition + ECS service + ALB target group + routing rules
5. Verify all ALB routing rules are correct

### Step 2: Merge PR

1. Merge `feat/multi-tenancy` → `main`
2. This triggers THREE deploy workflows simultaneously:
   - `deploy-query.yml` (shared/ changed)
   - `deploy-ingestion.yml` (shared/ changed)
   - `deploy-accounts.yml` (new service)

### Step 3: Monitor Deployments

Watch all three GitHub Actions workflows:

```bash
gh run list --workflow=deploy-query.yml --limit=1
gh run list --workflow=deploy-ingestion.yml --limit=1
gh run list --workflow=deploy-accounts.yml --limit=1
```

Each workflow:
1. Builds Docker image → pushes to ECR
2. Updates ECS task definition → deploys new service revision
3. Waits for ECS service stability (health checks pass)
4. Deploys frontend to Vercel (only after ECS is stable)

### Step 4: Verify

- [ ] `curl https://YOUR_DOMAIN/health` → 200 (query)
- [ ] `curl https://YOUR_DOMAIN/api/documents` with Cognito Bearer token → 200
- [ ] `curl https://YOUR_DOMAIN/api/me` with Cognito Bearer token → 200 (accounts)
- [ ] Old login endpoint returns 404: `curl -X POST https://YOUR_DOMAIN/api/auth/login` → 404
- [ ] Sign up via accounts frontend → verify email → redirected to query app with valid session
- [ ] Check DB: `SELECT email, name FROM users` — should show real email, not UUID

---

## Rollback Plan

If something goes wrong after merge:

### Quick Rollback (< 5 minutes)
1. **Revert the merge commit** on `main`:
   ```bash
   git revert -m 1 <merge-commit-sha>
   git push origin main
   ```
2. This triggers redeploy of all services with the old code
3. **Re-add old env vars** (`APP_PASSWORD`, `SECRET_KEY`) to ECS task definitions
4. The new `accounts`, `users`, `account_users` tables remain but are harmless (no old code references them)

### Nuclear Rollback
1. Force-deploy previous ECS task definition revisions:
   ```bash
   aws ecs update-service --cluster sip-cluster --service sip-query-service --task-definition sip-query:<previous-revision> --force-new-deployment
   aws ecs update-service --cluster sip-cluster --service sip-ingestion-service --task-definition sip-ingestion:<previous-revision> --force-new-deployment
   aws ecs update-service --cluster sip-cluster --service sip-worker-service --task-definition sip-worker:<previous-revision> --force-new-deployment
   ```
2. Scale down accounts service: `aws ecs update-service --cluster sip-cluster --service sip-accounts-service --desired-count 0`

### Migration Rollback
The migration only creates new tables + adds a nullable column. Downgrade is safe:
```bash
uv run alembic downgrade b2c3d4e5f6a7
```
This drops `accounts`, `users`, `account_users` tables and removes `feedback.user_id`.

---

## Known Limitations Post-Deploy

1. **First request is slow** — JWKS fetch from Cognito blocks the event loop (~1-2s). Subsequent requests use cached keys.
2. **DB connections are not pooled** — `_get_or_create_user()` opens a new psycopg2 connection per authenticated request. Acceptable at current scale; consider pgBouncer or async pooling if traffic grows.
3. **No user migration** — Existing users of the old password-based system need to create new Cognito accounts. There is no migration path for old sessions.
4. **`is_document_manager` defaults to `false`** — After deploy, all new users are read-only for ingestion. An admin must manually set `is_document_manager = true` in the DB for document managers:
   ```sql
   UPDATE users SET is_document_manager = true WHERE email = 'manager@example.com';
   ```
