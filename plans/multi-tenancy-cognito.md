# User Accounts & Multi-Tenancy via AWS Cognito

## Context

The SIP Document Analyzer currently uses a single shared password (`APP_PASSWORD`) that all users enter to get a JWT. There are no user accounts, no MFA, no OAuth, no email/password signup. As the product moves to `canopyhub.ai` with multiple end users, we need real authentication: user accounts with email signup, MFA, Google OAuth, forgot password, and role-based access (employees can access the ingestion UI; regular users cannot).

**AWS Cognito** handles all auth complexity (MFA, OAuth, email/SMS sending, password reset) so we don't build it from scratch. Our backend validates Cognito JWTs and maintains application-level user/account records in PostgreSQL.

---

## Architecture: Accounts Service

User/account management is a separate domain from query and ingestion. It gets its own service.

### New service: `accounts/`

```
accounts/
├── main.py              # FastAPI app, port 8002
├── api/
│   └── user_api.py      # GET /api/me, PATCH /api/me (future: admin endpoints)
├── user_service.py      # User lookup, profile updates
└── frontend/            # Landing page React app
```

- **Own ECS service:** `sip-accounts-service` (task def: `sip-accounts`)
- **Own Dockerfile:** `Dockerfile.accounts`
- **Own ECR repo:** `sip-accounts`
- **Own CI/CD workflow:** `deploy-accounts.yml`
- Imports from `shared/` like the other services

### Responsibility split

| Concern | Where | Why |
|---------|-------|-----|
| Cognito JWT validation | `shared/auth.py` | All services need it |
| `CurrentUser` dataclass | `shared/auth.py` | Used by all services |
| `require_auth`, `require_employee` | `shared/auth.py` | FastAPI dependencies used by all services |
| Auto-provisioning (`_get_or_create_user`) | `shared/auth.py` | Runs on first request to *any* service |
| `GET /api/me`, profile endpoints | `accounts/api/user_api.py` | User-facing API for account data |
| Landing page (login/signup/forgot-password) | `accounts/frontend/` | Auth UI |
| `accounts` + `users` tables | Same PostgreSQL database (for now) | See extraction principle below |

### ALB routing update

| Pattern | Target |
|---------|--------|
| `/api/documents*`, `/api/bundles*` | ingestion service |
| `/api/me*`, `/api/users*` | accounts service |
| Everything else | query service |

### Extraction principle: designing for a future repo split

The `accounts`, `users`, and `account_users` tables live in the shared PostgreSQL database for now, but we design as if they're in a separate database:

1. **Only `shared/auth.py` and `accounts/` read/write the `accounts`/`users`/`account_users` tables.** The query and ingestion services never touch those tables directly — they only receive a `CurrentUser` object from the `require_auth` dependency.

2. **Cross-references are soft by design.** The `feedback.user_id` FK is the only link from other tables to `users`. It uses `ON DELETE SET NULL` and stores a UUID — when databases split, this becomes a plain UUID column with no FK constraint. No data loss, no migration complexity.

3. **Connection string is isolated.** `_get_or_create_user()` in `shared/auth.py` uses `settings.database_url` today. When splitting, change it to a new `ACCOUNTS_DATABASE_URL` env var. No other service code changes.

4. **No joins across boundaries.** The query and ingestion services never JOIN against `accounts` or `users`. They get everything they need from the `CurrentUser` object passed through the dependency chain.

**When it's time to split:**
1. Stand up a new database for the accounts service
2. Migrate `accounts`, `users`, and `account_users` tables there
3. Point `ACCOUNTS_DATABASE_URL` at the new database
4. Drop the `feedback.user_id` FK constraint (keep the column as a plain UUID)
5. No changes to query or ingestion service code

---

## Phase 1: AWS Cognito Setup (Infrastructure only — no code)

**Goal:** Provision User Pool, App Clients, Google OAuth, and DNS.

### 1a. Cognito User Pool
- Pool name: `canopyhub-users` in `us-east-1`
- Sign-in: email as primary identifier
- Password policy: 8+ chars, upper + lower + number + symbol
- MFA: optional (users can enable), SMS + TOTP
- Email verification: required
- Account recovery: email

### 1b. Cognito Domain
- Custom domain: `auth.canopyhub.ai` (needs ACM cert in us-east-1)
- Fallback for initial testing: `canopyhub.auth.us-east-1.amazoncognito.com`

### 1c. Three App Clients (public, no client secret — SPA apps)
| Client | For | Callback URLs (prod) |
|--------|-----|---------------------|
| `canopyhub-landing` | canopyhub.ai | `https://canopyhub.ai/` |
| `canopyhub-sipsquirrel` | sipsquirrel.canopyhub.ai | `https://sipsquirrel.canopyhub.ai/` |
| `canopyhub-ingester` | ingester.canopyhub.ai | `https://ingester.canopyhub.ai/` |

All three: OAuth flow = Authorization Code with PKCE. Token validity: access 1hr, refresh 30d, ID 1hr. Add `localhost:*` callbacks for dev.

### 1d. Google OAuth Identity Provider
- Create Google OAuth 2.0 credentials in Google Cloud Console
- Add as federated identity provider in User Pool
- Map attributes: email, name
- Enable on all three app clients

### 1e. DNS
| Subdomain | Points to | Purpose |
|-----------|-----------|---------|
| `canopyhub.ai` | Vercel | Landing page |
| `sipsquirrel.canopyhub.ai` | Vercel | Query frontend |
| `ingester.canopyhub.ai` | Vercel | Ingestion frontend |
| `auth.canopyhub.ai` | Cognito custom domain | OAuth endpoints |

SSL: ACM certs for `auth.canopyhub.ai`. Vercel handles its own certs. The ALB/API routing is unchanged — Vercel rewrites `/api/*` to the ALB.

---

## Phase 2: Database Schema (Alembic Migration)

**Goal:** Add `accounts` and `users` tables; add `user_id` FK on `feedback`.

**Migration:** `YYYYMMDDHHMMSS_<rev>_add_accounts_and_users.py`

All safe DDL — no row rewrites:

```sql
CREATE TABLE IF NOT EXISTS accounts (
    account_id  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name        TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS users (
    user_id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    cognito_sub         TEXT NOT NULL UNIQUE,
    email               TEXT NOT NULL,
    name                TEXT,
    is_employee         BOOLEAN NOT NULL DEFAULT FALSE,
    tutorial_completed  BOOLEAN NOT NULL DEFAULT FALSE,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_login          TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS account_users (
    user_id     UUID NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    account_id  UUID NOT NULL REFERENCES accounts(account_id) ON DELETE CASCADE,
    role        TEXT NOT NULL DEFAULT 'owner',
    joined_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, account_id)
);

CREATE INDEX idx_users_cognito_sub ON users (cognito_sub);
CREATE INDEX idx_users_email ON users (email);
CREATE INDEX idx_account_users_account_id ON account_users (account_id);

-- Nullable column, no default = O(1) catalog update
ALTER TABLE feedback ADD COLUMN user_id UUID REFERENCES users(user_id) ON DELETE SET NULL;
```

**Design decisions:**
- **Many-to-many via `account_users` junction table** — a user can belong to multiple accounts (like switching between orgs). The `role` column (`'owner'`, `'member'`, etc.) controls permissions within each account. For now, auto-provisioning creates one account per user with `role='owner'`.
- **Account context via `X-Account-Id` header:** Since a user can belong to multiple accounts, every API request includes an `X-Account-Id` header specifying which account the user is operating as. `require_auth` validates that the user belongs to that account (checks `account_users`). If the header is missing, falls back to the user's first account (for backward compat and simplicity during early rollout). The frontend stores the active `account_id` in state and sends it with every request. For V1 (single account per user), the frontend auto-selects the only account. Later, an account switcher UI can be added without any backend changes.
- `cognito_sub` is the stable Cognito identifier (never changes even if user changes email).
- `is_employee` in our DB (not a Cognito custom attribute) — avoids Cognito admin API calls on every request; set manually in DB or via future admin endpoint.
- `tutorial_completed` — tracks whether the user has completed the query frontend tutorial. Defaults to `false` → new users see the tutorial welcome modal on first login. After completing the tutorial, the flag is set to `true` server-side via `PATCH /api/me`. Replaces the current `localStorage`-based approach so tutorial state persists across devices/browsers.
- No changes to `documents`, `bundles`, or `chunks` — see Discussion section at the bottom.

---

## Phase 3: Backend Auth Refactor

**Goal:** Replace HS256 self-signed JWT validation with RS256 Cognito JWT validation. Add user auto-provisioning and employee gating.

### 3a. Config changes — `shared/config.py`

Add new settings (keep old ones during transition):
```python
cognito_user_pool_id: str = ""        # e.g., "us-east-1_XXXXXXXXX"
cognito_region: str = "us-east-1"
cognito_app_client_ids: str = ""      # comma-separated: "client1,client2,client3"
```

Add `cognito_app_client_id_list` property (same pattern as `protected_bundle_id_list`).

### 3b. Rewrite `shared/auth.py`

**New responsibilities:**

1. **JWKS fetching + caching** — Fetch from `https://cognito-idp.{region}.amazonaws.com/{pool_id}/.well-known/jwks.json` once at startup. Cache in module-level variable. Re-fetch once on `kid` miss (handles key rotation).

2. **`validate_cognito_token(token: str) -> dict`** — Decode JWT header → find matching key by `kid` → verify RS256 signature → validate claims (`iss`, `exp`, `aud`/`client_id`, `token_use=access`). Library: keep `python-jose[cryptography]` (already a dependency, supports RS256).

3. **`CurrentUser` dataclass:**
   ```python
   @dataclass
   class CurrentUser:
       user_id: UUID
       account_id: UUID
       cognito_sub: str
       email: str
       name: str | None
       is_employee: bool
       tutorial_completed: bool
   ```

4. **`require_auth` dependency (rewritten)** — Validates Cognito JWT. Extracts `sub` and `email` from claims. Calls `_get_or_create_user(cognito_sub, email, name)` to find or auto-provision the user+account+account_users row in our DB. Updates `last_login`. Resolves account context: reads `X-Account-Id` header → validates user belongs to that account (checks `account_users`) → 403 if not a member. If header is missing, falls back to the user's first account. Returns `CurrentUser` with the resolved `account_id`.

5. **`require_employee` dependency** — Calls `require_auth`, then checks `is_employee`. Returns 403 if false.

6. **DB access** — Direct `psycopg2.connect(settings.database_url)` in `_get_or_create_user()` (matches existing patterns in the codebase). Single SELECT + optional INSERT in a transaction.

7. **Dual-mode for transition** — If `cognito_user_pool_id` is empty, fall back to old HS256 validation. Lets backend deploy before frontend cutover.

### 3c. Tutorial flag flow

The tutorial is currently gated by `localStorage` (`tutorial_completed=true`). With user accounts, we move this server-side:

1. **`GET /api/me`** returns `tutorial_completed` as part of the user profile (served by the accounts service, or inline in query service — TBD).
2. **Query frontend** reads `tutorial_completed` from the user profile on load. If `false` → show the tutorial welcome modal (same existing `TutorialContext` logic, but triggered by server state instead of localStorage).
3. **When tutorial completes** → `PATCH /api/me { "tutorial_completed": true }` updates the flag in the DB.
4. **On subsequent logins** → `tutorial_completed=true` in profile → tutorial suppressed.

This replaces the localStorage approach, so the tutorial state persists across devices and browsers. The existing `TutorialContext` and `TutorialOverlay` components stay the same — only the trigger source changes (server flag instead of localStorage).

### 3d. Update `query/main.py`
- Remove `auth_api` router include (line 131)
- `require_auth` still used as router dependency — no change to lines 134-137

### 3d. Update `ingestion/main.py`
- Remove `auth_api` router include (line 107)
- Change `_auth = [Depends(require_auth)]` to `_auth = [Depends(require_employee)]` (line 110)
- This gates all document/bundle endpoints behind employee check

### 3e. Update `query/api/feedback_api.py`
- Add `user: CurrentUser = Depends(require_auth)` as endpoint parameter
- Include `user.user_id` in the feedback INSERT

### 3f. Delete dead code
- `query/api/auth_api.py` — no longer needed
- `ingestion/api/auth_api.py` — no longer needed

---

## Phase 4: Landing Page (New React App)

**Goal:** Marketing page at canopyhub.ai with login/signup/forgot-password, redirecting authenticated users to sipsquirrel.

**Location:** `accounts/frontend/` (the landing page is the accounts service's frontend, same as how `query/frontend/` and `ingestion/frontend/` belong to their respective services)

**Stack:** React + TypeScript + Vite + Tailwind CSS 4 + `@aws-amplify/auth` (v6)

### Pages/routes
| Route | Purpose |
|-------|---------|
| `/` | Marketing landing page + "Sign In" / "Create Account" buttons |
| `/login` | Email + password form, "Sign in with Google" button, "Forgot password?" link |
| `/signup` | Email + password + name form, "Sign up with Google" |
| `/verify` | Email verification code entry (after signup) |
| `/forgot-password` | Enter email → receive code → enter code + new password |

### Landing page layout (v1 — minimal)
1. **Nav bar** — Canopy Hub logo left, "Sign In" / "Create Account" buttons right
2. **Hero** — Headline + subtitle + two CTAs ("Get Started" → signup, "Sign In" → login)
3. **Feature highlights** — 3 cards: plain-English queries, exact citations, built for environmental law
4. **Footer** — Copyright, Canopy Hub branding

Auth pages: centered card layout matching existing SIP Squirrel styling (`#faf8f4` bg, olive/brown brand palette, `font-lora` headings). Not a complex marketing site — just enough to look professional.

### MFA recovery
The MFA challenge screen includes a "Lost access to your device?" link that shows a message: "Contact support at [support email] and we'll help you regain access." For now, admins resolve this manually via the Cognito console (`AdminSetUserMFAPreference` API to disable MFA for the locked-out user). Future: self-service backup codes or an admin dashboard in the accounts service.

### Amplify configuration
```typescript
Amplify.configure({
  Auth: {
    Cognito: {
      userPoolId: import.meta.env.VITE_COGNITO_POOL_ID,
      userPoolClientId: import.meta.env.VITE_COGNITO_CLIENT_ID,
      loginWith: {
        oauth: {
          domain: 'auth.canopyhub.ai',
          scopes: ['openid', 'email', 'profile'],
          redirectSignIn: ['https://canopyhub.ai/'],
          redirectSignOut: ['https://canopyhub.ai/'],
          responseType: 'code',
        }
      }
    }
  }
})
```

### Post-login redirect
After successful auth → `window.location.href = 'https://sipsquirrel.canopyhub.ai'`

### Cross-subdomain auth pattern
Each frontend (landing, sipsquirrel, ingester) uses `@aws-amplify/auth` independently. Cognito maintains its own session cookies on `auth.canopyhub.ai`. When a user logs in on the landing page, their Cognito session is established. When sipsquirrel initiates its own Cognito OAuth flow, the session is already active → Cognito redirects back with tokens immediately (no re-entering credentials).

For "direct visit to sipsquirrel.canopyhub.ai" without prior login: the Amplify SDK detects no session → redirects to `canopyhub.ai/login`. After login → redirect back to sipsquirrel.

### Deployment
New Vercel project linked to `landing/` directory, domain `canopyhub.ai`.

---

## Phase 5: Query Frontend Auth Changes

**Goal:** Replace password login with Cognito session-based auth.

### Changes in `query/frontend/`

1. **Install `@aws-amplify/auth`**

2. **New: `src/auth/cognitoConfig.ts`** — Amplify configuration (User Pool + sipsquirrel app client ID from env vars)

3. **Rewrite `src/hooks/useAuth.ts`:**
   - Remove `login(password)` function
   - Use Amplify `fetchAuthSession()` to check auth state
   - Not authenticated → redirect to `canopyhub.ai/login?redirect=sipsquirrel`
   - Authenticated → get access token JWT from session
   - `logout()` → Amplify `signOut()` + redirect to canopyhub.ai
   - Token refresh handled automatically by Amplify

4. **Update `src/api/client.ts`:**
   - Replace `localStorage.getItem(TOKEN_KEY)` with async Amplify session token fetch
   - Add `X-Account-Id` header to every request (read from auth context / user profile)
   - On 401 → redirect to landing page (not reload)
   - On 403 → show "not a member of this account" error

5. **Update `src/api/streaming.ts`:**
   - `authHeaders()` becomes async (fetches token from Amplify session)
   - Both `streamQuery` and `streamAgentQuery` await it

6. **Delete `src/components/LoginPage.tsx`**

7. **Update `src/App.tsx`:**
   - Remove `<LoginPage>` render path
   - While checking session → loading spinner
   - Not authenticated → redirect (handled by useAuth)

8. **Add logout button to `Sidebar.tsx`** — currently no logout exists

9. **Account context in API layer:**
   - On auth, fetch user profile (`GET /api/me`) → response includes `accounts[]` (list of accounts the user belongs to)
   - Store active `account_id` in React state (for V1, auto-select the single account)
   - `client.ts` and `streaming.ts` include `X-Account-Id: <account_id>` in every request
   - Later: add an account switcher component that updates the active `account_id`

10. **Wire tutorial flag to server state:**
   - On auth, fetch user profile (`GET /api/me`) → read `tutorial_completed`
   - Pass `tutorial_completed` into `TutorialContext` as the initial state (replaces `localStorage.getItem('tutorial_completed')`)
   - When `TutorialContext.complete()` fires → `PATCH /api/me { "tutorial_completed": true }` + update local state
   - Remove `localStorage` tutorial reads/writes (server is now the source of truth)

---

## Phase 6: Ingestion Frontend Auth Changes

Same Cognito integration as Phase 5, with one addition:

- **Employee gating UX:** Backend returns 403 for non-employees. The frontend handles this by showing an access-denied message ("You don't have access to the document manager. Contact an administrator.") rather than silently failing.
- Optionally call `GET /api/me` on load to show the access-denied message immediately (better UX than waiting for the first 403).

---

## Phase 7: CI/CD Changes

### New workflow: `deploy-landing.yml`
- Trigger: push to main when `landing/**` changes
- Deploys to Vercel (same pattern as query/ingestion frontend deploys)
- New secret: `VERCEL_LANDING_PROJECT_ID`

### Updates to existing workflows
- `deploy-query.yml` / `deploy-ingestion.yml`: no changes needed
- `test.yml`: add landing page build check; update auth tests for Cognito JWT validation

### New ECS env vars (all three task definitions)
- `COGNITO_USER_POOL_ID`
- `COGNITO_REGION`
- `COGNITO_APP_CLIENT_IDS`

### Vercel env vars (per project)
- `VITE_COGNITO_POOL_ID`
- `VITE_COGNITO_CLIENT_ID` (unique per app)
- `VITE_COGNITO_REGION`

---

## Phase 8: Migration & Cutover

### Deployment order
1. **Phase 2** (DB migration) — no impact on running system
2. **Phase 3** (backend auth refactor with dual-mode) — `COGNITO_USER_POOL_ID` left empty initially, old auth still works
3. **Phase 1** (Cognito setup) — provision User Pool + clients + DNS
4. Set `COGNITO_USER_POOL_ID` env var on ECS → backend switches to Cognito mode
5. Deploy Phases 4+5+6 (landing page + both frontends) to Vercel simultaneously
6. Manually create employee records: INSERT into `users` with `is_employee=true` for yourself and the lawyer after they sign up
7. Verify end-to-end flows

### After cutover (1-2 weeks)
- Remove dual-mode code from `shared/auth.py`
- Remove `app_password`, `secret_key` settings from `shared/config.py`
- Remove old Vercel domain origins from CORS lists
- Remove old `sip_token` localStorage references

### User communication
Small user base → send email: "We've upgraded to user accounts. Create yours at canopyhub.ai."

---

## Phase 9: Testing

### Backend (`tests/test_auth.py` — full rewrite)
- **JWT validation:** valid token → `CurrentUser`; expired → 401; wrong issuer → 401; wrong audience → 401; unknown kid → JWKS refresh → 401; malformed → 401; missing `sub` → 401
- **Auto-provisioning:** first request creates account + user; second request returns existing; `last_login` updated
- **Employee gating:** `require_employee` with `is_employee=true` → passes; `is_employee=false` → 403
- **Mocking:** Mock JWKS endpoint; generate test JWTs with test RSA key pair; mock DB

### Frontend
- Amplify config loads correctly
- Redirect when unauthenticated
- Token injection into API requests
- 401 → redirect to landing page
- 403 on ingestion → access denied UI

### E2E (manual)
- Signup → verify email → login → redirect to sipsquirrel → make a query
- Google OAuth flow
- Employee access to ingestion → success; non-employee → 403
- Token expiry → automatic refresh
- Direct visit to sipsquirrel without prior login → redirect → login → back to sipsquirrel

---

## Discussion: `account_id` on Document Tables

**Question:** Add `account_id` to `documents`/`bundles`/`chunks` now (for future per-org doc stores)?

**Recommendation: Wait.**

| Factor | Now | Later |
|--------|-----|-------|
| DDL cost | O(1) nullable column | O(1) nullable column — same |
| Backfill | None needed (NULL for shared store) | Batch update existing rows to "system" account |
| Query changes | Must add `WHERE account_id IS NULL OR account_id = ?` everywhere — complex | Only when the feature is built |
| Index cost | Ongoing write overhead on a potentially large chunks table | Only when needed |
| Risk | Over-engineering; design may change when multi-tenant requirements are clearer | Trivial migration; no penalty for deferring |

The migration cost later is low (nullable column = O(1), batch backfill per project rules). The query-layer complexity of filtering by account_id everywhere is significant and should only be added when actually building multi-tenant doc stores.

**If you feel strongly about preparing:** Adding nullable columns with no indexes and no code references is harmless. But I recommend against it.

---

## Privacy & Data Retention

### Context

User IDs are now tied to feedback records, and future conversation history will also be per-user. Legal professionals' queries may contain sensitive strategy information. This requires a deliberate privacy posture.

### Current protections (implemented)

- **RDS encryption at rest** — Verify this is enabled in the RDS console (Configuration → Encryption). Protects against physical access to disk/snapshots.
- **Encryption in transit** — RDS enforces TLS for connections.
- **DB access controls** — Credentials in Secrets Manager, IAM-scoped to ECS task roles. No direct DB access except through bastion/SSM.
- **Soft-delete on `users`** — `deleted_at TIMESTAMPTZ` column. Auth layer filters out deleted users (`WHERE deleted_at IS NULL`). Allows a grace period before hard-delete.
- **Feedback orphaning** — `feedback.user_id ON DELETE SET NULL` means deleting a user unlinks their feedback (keeps it for product improvement, but no longer attributable).

### Future: conversation history

When building conversation history storage:

1. **FK strategy:** `conversations.user_id REFERENCES users(user_id) ON DELETE CASCADE` — deleting a user deletes all their conversations entirely (unlike feedback which is orphaned).
2. **Soft-delete:** Add `deleted_at` on conversations table too — users can "delete" conversations without immediate data loss.
3. **Data retention policy:** Define a retention window (e.g. 90 days for soft-deleted records, 1 year for active records). Run a periodic cleanup job to hard-delete expired records.
4. **Application-level encryption (if required):** If a law firm client requires it, encrypt conversation content with per-account KMS keys. The pattern:
   - One KMS key per `account_id` (not per user — account owner can access all org data)
   - Encrypt/decrypt in the service layer before writing/reading
   - Store encrypted blobs in TEXT columns — no schema change needed
   - Trade-off: encrypted columns can't be searched, indexed, or aggregated
   - This is additive — can be added later without migration

### Pre-launch checklist

- [x] RDS encryption at rest enabled (migrated to `sip-postgres-encrypted`, 2026-03-13)
- [ ] Verify DB credentials are only in Secrets Manager with tight IAM scoping
- [ ] Add a privacy policy page to the landing site (what data is stored, how long, deletion rights)
- [ ] Test user deletion flow: soft-delete → verify auth rejects → verify feedback orphaned

---

## Phase Sequencing

| Phase | Dependencies | Can Deploy Independently? |
|-------|-------------|--------------------------|
| 1. Cognito Setup | None (infrastructure) | Yes |
| 2. DB Migration | None | Yes (new tables, no impact) |
| 3. Backend Auth Refactor | Phase 1 + 2 | Yes (dual-mode with env var toggle) |
| 4. Landing Page | Phase 1 | Yes (but useless without Phase 5/6) |
| 5. Query Frontend | Phase 1 + 3 | Yes (with Phase 3 in Cognito mode) |
| 6. Ingestion Frontend | Phase 1 + 3 | Yes (with Phase 3 in Cognito mode) |
| 7. CI/CD | Phase 4 | After landing page exists |
| 8. Migration/Cutover | All above | Coordinated deploy |
| 9. Testing | Throughout | Continuous |
| 10. Documentation | After all phases | Yes |

**Recommended order:** 1 → 2 → 3 → 4 → 5 + 6 → 7 → 8 (cutover) → 9 (final verification) → 10 (documentation) → cleanup

---

## Phase 10: Documentation & Flowcharts

**Goal:** Update all project documentation to reflect the new auth architecture, accounts service, and domain structure.

### CLAUDE.md updates
- Add accounts service to Project Overview and Tech Stack
- Add `accounts/` to Project Structure tree
- Update Auth section (replace APP_PASSWORD/JWT description with Cognito + accounts service)
- Add Cognito config env vars to Environment Setup
- Update Common Tasks (new service startup, accounts endpoints)
- Update Service Layer Architecture diagram (add accounts service)
- Add `accounts` scope to Commit Messages valid scopes
- Update Current Phase / Completed Phases (add multi-tenancy)

### PROJECT_PLAN.md updates
- Add multi-tenancy / user accounts as a completed phase
- Update architecture description

### New flowcharts
- **`flowcharts/auth-flow.md`** — Cognito authentication flow: signup → email verification → login → MFA challenge → token issuance → cross-subdomain session → backend JWT validation → auto-provisioning
- **`flowcharts/accounts-service.md`** — Accounts service architecture: how it fits alongside query/ingestion, ALB routing, the extraction principle for future repo split

### Update existing flowcharts
- **`flowcharts/aws-architecture.md`** — Add accounts service (ECS service, ECR repo, Dockerfile), Cognito User Pool, `auth.canopyhub.ai` domain, updated ALB routing rules, landing page on Vercel
- Update the key resources table with new AWS resources (Cognito, accounts ECS service, etc.)

### Memory updates
- Update session memory with new architecture details (accounts service, Cognito, domain structure)

---

## Files to Modify

| File | Action |
|------|--------|
| `shared/config.py` | Add Cognito settings |
| `shared/auth.py` | Full rewrite: Cognito JWT validation, CurrentUser, auto-provisioning, require_employee |
| `query/main.py` | Remove auth_api router, add /api/me endpoint |
| `ingestion/main.py` | Remove auth_api router, change to require_employee, add /api/me endpoint |
| `query/api/auth_api.py` | Delete |
| `ingestion/api/auth_api.py` | Delete |
| `query/api/feedback_api.py` | Add user_id to feedback INSERT |
| `query/frontend/src/hooks/useAuth.ts` | Rewrite for Cognito |
| `query/frontend/src/api/client.ts` | Async token from Amplify |
| `query/frontend/src/api/streaming.ts` | Async authHeaders |
| `query/frontend/src/components/LoginPage.tsx` | Delete |
| `query/frontend/src/App.tsx` | Remove LoginPage path, add loading state |
| `query/frontend/src/components/layout/Sidebar.tsx` | Add logout button |
| `ingestion/frontend/src/hooks/useAuth.ts` | Rewrite for Cognito |
| `ingestion/frontend/src/components/LoginPage.tsx` | Delete |
| `ingestion/frontend/src/App.tsx` | Remove LoginPage path, add 403 handling |
| `landing/` | New React app (entire directory) |
| `alembic/versions/` | New migration for accounts + users tables |
| `tests/test_auth.py` | Full rewrite |
| `.github/workflows/deploy-accounts.yml` | New workflow for accounts service + landing page |
| `CLAUDE.md` | Update auth, project structure, env vars, architecture |
| `PROJECT_PLAN.md` | Add multi-tenancy as completed phase |
| `flowcharts/auth-flow.md` | New: Cognito auth flow diagram |
| `flowcharts/accounts-service.md` | New: accounts service architecture diagram |
| `flowcharts/aws-architecture.md` | Update: add Cognito, accounts service, new ALB rules |
