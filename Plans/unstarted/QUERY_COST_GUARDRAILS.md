# Query Cost Guardrails Plan

This plan adds three layers of protection against runaway LLM spend: request-level
deduplication to prevent accidental re-submissions, per-endpoint rate limiting, and a
user-configurable cost circuit breaker that hard-stops calls before a spending threshold
is crossed.

**Background:** A bug in `@microsoft/fetch-event-source` caused each user submission to
re-POST up to three times when the browser tab was switched during a streaming response.
That bug is fixed (`openWhenHidden: true` in `streaming.ts`). These guardrails are the
belt-and-suspenders layer that limits blast radius if any similar issue surfaces again.

---

## Guardrail 1: Request ID Deduplication

The frontend generates a UUID per user submission and includes it in every request.
The backend tracks recently-processed IDs (60-second TTL) and returns 429 immediately
for any duplicate, no matter how the duplicate was generated.

### Frontend changes

**`frontend/src/hooks/useConversation.ts`**

- In `sendMessage`, generate `const requestId = crypto.randomUUID()` once per user
  submission (not per pending-queue fire — the same ID must be forwarded when a queued
  call is promoted to active, so the de-dup window covers reconnect races too).
- Store `requestId` alongside the other queued args in `PendingCall`.
- Pass `request_id: requestId` in the body to `streamQuery` and `streamAgentQuery`.

**`frontend/src/api/streaming.ts`**

- Add `request_id?: string` to the payload objects passed to both fetch calls.

**`frontend/src/types/api.ts`**

- Add `request_id?: string` to `QueryRequest` and `AgentRequest`.

### Backend changes

**`app/api/dedup.py`** (new file)

```python
class RequestDeduplicator:
    """In-memory deduplication of recently-processed request IDs.

    Stores (request_id → processed_at) pairs. IDs expire after TTL seconds.
    Expired entries are pruned on each check to avoid unbounded growth.
    Thread-safe via asyncio (single-threaded event loop); no lock needed.
    """
    def __init__(self, ttl_seconds: int = 60) -> None: ...

    def check_and_register(self, request_id: str) -> bool:
        """Return True if this ID is new (should proceed). False = duplicate (reject)."""
        ...
```

A module-level singleton `deduplicator = RequestDeduplicator()` is created here and
imported by the API handlers.

**`app/models/schemas.py`**

- Add `request_id: str | None = None` to `QueryRequest` and `AgentRequest`.

**`app/api/queries_api.py`** and **`app/api/agent_api.py`**

- At the top of each handler, before calling the service:
  ```python
  if request.request_id and not deduplicator.check_and_register(request.request_id):
      raise HTTPException(status_code=429, detail="Duplicate request ID — already processing this submission.")
  ```

### Notes

- Requests without a `request_id` (e.g., direct API calls, existing scripts) are not
  affected — the check is skipped when the field is absent.
- The 60-second TTL covers the longest realistic agent run (~60s synthesis). A pending
  call promoted from the queue carries the original ID, so the dedup window is always
  measured from when the user clicked send, not from when the call was promoted.
- TTL is not configurable via env var (overkill for this use case — 60s is correct).

---

## Guardrail 2: Per-Endpoint Rate Limiting

API-level rate limiting using `slowapi` (the standard Starlette/FastAPI rate limiter).
Limits are per IP, configurable via env vars, and can be disabled by setting the value
to `"0/minute"`.

### New dependency

```
slowapi>=0.1.9
```

Add to `pyproject.toml` dependencies.

### Backend changes

**`app/config.py`**

```python
# ── Rate limiting ──────────────────────────────────────────────────────────────
# Limits apply per source IP. Format: "N/minute" or "N/hour".
# Set to "0/minute" to disable rate limiting (e.g., in tests or local dev).
query_rate_limit: str = "30/minute"   # QUERY_RATE_LIMIT
agent_rate_limit: str = "10/minute"   # AGENT_RATE_LIMIT
```

The defaults are intentionally generous (this is a single-user tool). Tighten in
production if the tool is ever multi-tenant.

**`app/main.py`**

```python
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.util import get_remote_address
from slowapi.errors import RateLimitExceeded

limiter = Limiter(key_func=get_remote_address)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
```

**`app/api/queries_api.py`**

```python
@router.post("/query")
@limiter.limit(settings.query_rate_limit)
async def query_endpoint(request: Request, ...):
    ...
```

**`app/api/agent_api.py`**

```python
@router.post("/agent")
@limiter.limit(settings.agent_rate_limit)
async def agent_endpoint(request: Request, ...):
    ...
```

When the limit is exceeded, `slowapi` returns a 429 with a `Retry-After` header.
The frontend's `onError` callback already surfaces this as an error message.

---

## Guardrail 3: Cost Circuit Breaker

User-configurable spending thresholds. When a threshold is crossed, LLM calls are
refused with a clear error until the window resets. Thresholds are set in `.env` and
default to disabled (0 = off). This is designed as a personal safeguard the user
controls, not an admin restriction.

### New config settings

**`app/config.py`**

```python
# ── Cost circuit breaker ───────────────────────────────────────────────────────
# Spending thresholds — LLM calls are refused once the threshold is crossed.
# 0.0 = disabled. All values are in USD.
#
# cost_hourly_limit_usd:   Maximum spend in any rolling 60-minute window.
#                          Good for "I don't want to spend more than $X in a session."
# cost_daily_limit_usd:    Maximum spend in any rolling 24-hour window.
#                          Good for "I don't want to spend more than $X per day."
# cost_per_query_limit_usd: Maximum spend on a single query or agent run.
#                          Catches runaway agent loops — if a single run exceeds this,
#                          it is interrupted before the next LLM call.
cost_hourly_limit_usd: float = 0.0    # COST_HOURLY_LIMIT_USD
cost_daily_limit_usd: float = 0.0     # COST_DAILY_LIMIT_USD
cost_per_query_limit_usd: float = 0.0 # COST_PER_QUERY_LIMIT_USD
```

**`.env.example`**

```dotenv
# ── Cost circuit breaker ────────────────────────────────────────────────────────
# Set any limit to 0.0 to disable it. All values in USD.
# COST_HOURLY_LIMIT_USD=1.00    # Refuse LLM calls if >$1 spent in last 60 minutes
# COST_DAILY_LIMIT_USD=5.00     # Refuse LLM calls if >$5 spent in last 24 hours
# COST_PER_QUERY_LIMIT_USD=0.50 # Interrupt any single query/agent run that exceeds $0.50
```

### New module: `app/cost/circuit_breaker.py`

```python
class CostLimitExceededError(Exception):
    """Raised when a configured cost threshold has been crossed."""
    def __init__(self, limit_type: str, limit_usd: float, actual_usd: float) -> None:
        self.limit_type = limit_type    # "hourly" | "daily" | "per_query"
        self.limit_usd = limit_usd
        self.actual_usd = actual_usd
        super().__init__(
            f"Cost limit exceeded: {limit_type} limit ${limit_usd:.2f}, "
            f"actual ${actual_usd:.4f}"
        )


class CostCircuitBreaker:
    """Reads usage.jsonl to check spend against configured thresholds.

    Called at the start of each LLM pipeline invocation (before any API call).
    Raises CostLimitExceededError if any enabled threshold is exceeded.

    Reads the JSONL file on each check — cheap (most files are small) and ensures
    accuracy without maintaining in-process state that could drift from the log.
    """
    def check(self, current_query_cost_usd: float = 0.0) -> None:
        """Check all enabled thresholds. Raise CostLimitExceededError if any is exceeded.

        Args:
            current_query_cost_usd: Accumulated cost for the current in-progress
                query (for per_query checks mid-agent-run). Pass 0.0 for pre-flight checks.
        """
        ...

    def _read_recent_usage(self, window_seconds: int) -> list[UsageRecord]: ...
    def _sum_cost(self, records: list[UsageRecord]) -> float: ...
```

A module-level singleton `circuit_breaker = CostCircuitBreaker()` is exported from
`app/cost/__init__.py`.

### Wire-up points

**`app/query/query_service.py`** — `query()` and `stream_query()`:

```python
from app.cost.circuit_breaker import circuit_breaker, CostLimitExceededError

# At the top of each method, before retrieval:
circuit_breaker.check()
```

**`app/query/agent_service.py`** — at the start of each tool-calling turn inside the
loop:

```python
# Check per-query limit mid-run using accumulated cost so far
circuit_breaker.check(current_query_cost_usd=self._total_usage.cost_usd)
```

This catches a runaway agent that is accumulating cost turn by turn, not just at the
start of a request.

**`app/api/queries_api.py`** and **`app/api/agent_api.py`**:

```python
except CostLimitExceededError as exc:
    raise HTTPException(
        status_code=429,
        detail=f"Cost limit reached: {exc.limit_type} limit of ${exc.limit_usd:.2f}. "
               f"Current spend: ${exc.actual_usd:.4f}."
    )
```

### Frontend changes

The existing `onError` callback already renders an error banner on the message. Add a
specific visual treatment for cost limit errors so the user understands what happened
and can act on it.

**`frontend/src/hooks/useConversation.ts`**

- Detect cost limit errors by checking `err.message` for the 429 / "Cost limit" pattern.
- Set a new `costLimitHit: boolean` field on the `Message` (alongside the existing
  `error` field).

**`frontend/src/components/conversation/MessageBubble.tsx`**

- When `costLimitHit` is true, render an amber banner:
  > **Spending limit reached.** This query was stopped to protect your budget. Adjust
  > `COST_HOURLY_LIMIT_USD` / `COST_DAILY_LIMIT_USD` in your `.env` file to continue.

---

## Implementation Order

| Step | Component | What it delivers |
|------|-----------|-----------------|
| 1 | `app/api/dedup.py` + schema + handler changes | Stops duplicate submissions at the API boundary regardless of client-side bugs |
| 2 | Frontend `request_id` wiring | Connects client submissions to step 1 |
| 3 | `slowapi` + config + handler decorators | Per-IP rate limiting on query + agent endpoints |
| 4 | `app/cost/circuit_breaker.py` + config settings | Core circuit breaker logic (reads existing usage.jsonl) |
| 5 | Wire circuit breaker into query/agent services | Enforces hourly + daily limits |
| 6 | Per-query mid-run check in AgentService | Interrupts runaway agent loops |
| 7 | Frontend cost limit error handling + banner | User-facing feedback when a limit is hit |

Steps 1–2 should be done together. Steps 4–7 should be done together (the frontend
banner is only useful once the backend actually raises the error). Step 3 is independent.

---

## Testing

- **Deduplication:** submit the same `request_id` twice within 60s; assert second call
  returns 429. Submit the same ID after 61s; assert it succeeds.
- **Rate limiting:** mock rapid requests from one IP beyond the configured limit; assert
  429 with `Retry-After`. Verify `QUERY_RATE_LIMIT=0/minute` disables limiting.
- **Circuit breaker:**
  - Seed `usage.jsonl` with synthetic records totalling just above each threshold.
  - Assert `circuit_breaker.check()` raises `CostLimitExceededError` with correct
    `limit_type` and amounts.
  - Assert that when all limits are 0.0 (disabled), no exception is raised regardless
    of spend.
  - Agent mid-run check: assert that `check(current_query_cost_usd=X)` raises when X
    exceeds `cost_per_query_limit_usd`.
