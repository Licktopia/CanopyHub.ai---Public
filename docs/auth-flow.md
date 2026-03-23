# Cognito Authentication Flow

How users sign up, log in, reset passwords, and how sessions are validated across
the three frontends (canopyhub.ai, sipsquirrel, ingester) and backend services.
Source: `shared/auth.py`, `accounts/frontend/`, `query/frontend/src/hooks/useAuth.ts`,
plan: `plans/multi-tenancy-cognito.md`.

---

## 1 — Signup Flow

```mermaid
flowchart TD
    S1["User visits canopyhub.ai"] --> S2["Clicks 'Create Account'"]
    S2 --> S3["Signup form\nemail + password + name"]
    S3 --> S4["Amplify signUp()\nemail, password, name\n→ Cognito CreateUser"]
    S4 --> S5["Cognito sends\nverification email\n(6-digit code)"]
    S5 --> S6["User enters code\non /verify page"]
    S6 --> S7["Amplify confirmSignUp()\nemail + code\n→ Cognito ConfirmSignUp"]
    S7 --> S8{Success?}
    S8 -->|Yes| S9["Redirect to /login\nwith success message"]
    S8 -->|No — invalid/expired code| S10["Show error\n'Invalid code, try again'\nOption to resend code"]
    S10 --> S6
```

---

## 2 — Login Flow

```mermaid
flowchart TD
    L1["User visits canopyhub.ai/login\n(or redirected from sipsquirrel/ingester\nwith ?redirect= param)"] --> L2["Login form\nemail + password"]
    L2 --> L3["Amplify signIn()\nemail + password"]
    L3 --> L4{Cognito response?}

    L4 -->|SUCCESS| L5["Cognito returns tokens\naccess + id + refresh"]
    L4 -->|MFA_REQUIRED| L6["MFA challenge screen\nenter TOTP code"]
    L4 -->|NEW_PASSWORD_REQUIRED| L7["Force change password form"]
    L4 -->|USER_NOT_CONFIRMED| L8["Redirect to /verify\nresend confirmation code"]

    L6 --> L9["Amplify confirmSignIn()\nTOTP code"]
    L9 --> L5

    L5 --> L10{"?redirect= param\npresent?"}
    L10 -->|Yes| L11["Redirect to ?redirect= URL\ne.g., sipsquirrel.canopyhub.ai"]
    L10 -->|No| L12["Redirect to\nsipsquirrel.canopyhub.ai\n(default)"]
```

---

## 3 — Session Check on App Load

```mermaid
flowchart TD
    A1["Query or ingestion frontend loads\n(sipsquirrel / ingester)"] --> A2["useAuth() hook mounts"]
    A2 --> A3["Amplify fetchAuthSession()"]
    A3 --> A4{Valid session?}

    A4 -->|Yes — tokens present| A5["Extract access token JWT\nfrom session"]
    A4 -->|No — no session / expired refresh| A6["Redirect to\ncanopyhub.ai/login?redirect=currentUrl"]

    A5 --> A7["GET /api/me\nfetch user profile\n(account_id, is_document_manager,\ntutorial_completed)"]
    A7 --> A8["Store in auth context:\nuser profile + active account_id\n+ access token"]
    A8 --> A9["Render authenticated app"]

    A6 --> A10["User logs in on canopyhub.ai\n(see Login Flow above)"]
    A10 --> A11["Redirect back to original URL\nvia ?redirect= param"]
    A11 --> A1
```

---

## 4 — API Request Authentication

```mermaid
flowchart TD
    subgraph "Frontend (React)"
        R1["Component triggers API call\n(query, upload, feedback, etc.)"]
        R1 --> R2["Axios interceptor fires"]
        R2 --> R3["fetchAuthSession()\ngets fresh access token\n(auto-refreshed by Amplify\nif expired)"]
        R3 --> R4["Attach headers:\nAuthorization: Bearer <access_token>\nX-Account-Id: <account_id>"]
    end

    R4 --> R5["HTTPS request to backend\nvia ALB"]

    subgraph "Backend (FastAPI)"
        R5 --> R6["require_auth() dependency"]
        R6 --> R7["Extract Bearer token\nfrom Authorization header"]
        R7 --> R8["validate_cognito_token()\nDecode JWT header → find kid\nin cached JWKS → verify RS256\nsignature → validate claims:\niss, exp, aud/client_id,\ntoken_use=access"]
        R8 --> R9{Valid?}
        R9 -->|No| R10["401 Unauthorized\n(expired / bad signature /\nwrong issuer / unknown kid)"]
        R9 -->|Yes| R11["Extract sub + email\n+ cognito_name from JWT claims"]
        R11 --> R12["_get_or_create_user()\nSELECT by cognito_sub\nIf not found → INSERT user\n+ INSERT account\n+ INSERT account_users\n(auto-provision on first login)"]
        R12 --> R13["Resolve account context:\nread X-Account-Id header\nvalidate user ∈ account\n(check account_users)\nfallback: user's first account"]
        R13 --> R14{Account valid?}
        R14 -->|No — not a member| R15["403 Forbidden"]
        R14 -->|Yes| R16["Update last_login\nReturn CurrentUser:\nuser_id, account_id,\ncognito_sub, email, username,\nis_document_manager, tutorial_completed"]
    end

    R16 --> R17["Endpoint handler executes\nwith CurrentUser injected"]
```

---

## 5 — Forgot Password Flow

```mermaid
flowchart TD
    F1["User clicks 'Forgot password?'\non /login page"] --> F2["Redirect to /forgot-password"]
    F2 --> F3["Enter email address"]
    F3 --> F4["Amplify resetPassword()\nemail → Cognito\nForgotPassword API"]
    F4 --> F5["Cognito sends\npassword reset code\nvia email"]
    F5 --> F6["User enters:\n6-digit code\n+ new password\n+ confirm password"]
    F6 --> F7["Amplify confirmResetPassword()\nemail + code + newPassword"]
    F7 --> F8{Success?}
    F8 -->|Yes| F9["Redirect to /login\nwith success message\n'Password updated'"]
    F8 -->|No — invalid code / weak password| F10["Show error\n'Invalid code' or\n'Password does not meet requirements'"]
    F10 --> F6
```

---

## 6 — Logout

```mermaid
flowchart TD
    O1["User clicks 'Sign out'\nin sidebar"] --> O2["Amplify signOut()\nclears local session +\ninvalidates Cognito tokens"]
    O2 --> O3["Redirect to\ncanopyhub.ai"]
```

---

## Cross-Subdomain Session Pattern

```mermaid
flowchart TD
    subgraph "canopyhub.ai (landing)"
        C1["User logs in\nAmplify signIn()"]
        C1 --> C2["Cognito session established\non auth.canopyhub.ai\n(session cookies)"]
    end

    subgraph "sipsquirrel.canopyhub.ai"
        C3["App loads\nfetchAuthSession()"]
        C3 --> C4{Cognito session\non auth.canopyhub.ai?}
        C4 -->|Yes — session exists| C5["Cognito returns tokens\nimmediate redirect\n(no credentials re-entry)"]
        C4 -->|No — no session| C6["Redirect to\ncanopyhub.ai/login\n?redirect=sipsquirrel"]
    end

    subgraph "ingester.canopyhub.ai"
        C7["App loads\nfetchAuthSession()"]
        C7 --> C8{Cognito session?}
        C8 -->|Yes| C9["Tokens returned\n+ require_document_manager check"]
        C8 -->|No| C10["Redirect to\ncanopyhub.ai/login\n?redirect=ingester"]

        C9 --> C11{is_document_manager?}
        C11 -->|Yes| C12["Render ingestion app"]
        C11 -->|No — 403 from backend| C13["Show access-denied message\n'Contact an administrator'"]
    end

    C2 -.->|"shared Cognito session\non auth.canopyhub.ai"| C4
    C2 -.->|"shared Cognito session"| C8
```

---

## JWKS Caching Strategy

The backend caches Cognito's public keys to avoid fetching them on every request:

1. **Startup:** Fetch JWKS from `https://cognito-idp.{region}.amazonaws.com/{pool_id}/.well-known/jwks.json`
2. **Cache:** Store in module-level variable (in-memory, lives for process lifetime)
3. **On `kid` miss:** Re-fetch JWKS once (handles key rotation), then validate again
4. **Still missing after re-fetch:** Reject token with 401

---

## Relevant files

| File | Role |
|------|------|
| `shared/auth.py` | `validate_cognito_token()`, `require_auth`, `require_document_manager`, `_get_or_create_user()`, `CurrentUser` |
| `shared/config.py` | `cognito_user_pool_id`, `cognito_region`, `cognito_app_client_ids` |
| `accounts/frontend/` | Landing page: signup, login, verify, forgot-password pages |
| `query/frontend/src/hooks/useAuth.ts` | Amplify session check, redirect logic, logout |
| `query/frontend/src/api/client.ts` | Axios interceptor: async token fetch, X-Account-Id header |
| `query/frontend/src/api/streaming.ts` | Async `authHeaders()` for SSE streaming |
| `ingestion/frontend/src/hooks/useAuth.ts` | Same Cognito integration + employee gating UX |
| `plans/multi-tenancy-cognito.md` | Full implementation plan |
