# Known Issues

Tracks conscious deferrals, known edge cases, and rough edges that have been
acknowledged but not yet addressed. Each entry includes what triggers the issue,
what the user experiences, and the direction for a future fix.

---

## KI-001 — Unhandled exception in agent tool loop leaves SSE stream without a `done` event

**Status:** Open
**Discovered:** Phase 4 agent development
**Affects:** `POST /api/agent?stream=true`

**What triggers it:**
An unhandled exception in the agent tool-calling loop (e.g. all rate-limit retries
exhausted during a `chat()` call, or any other unexpected error between tool turns).

**What happens:**
The exception propagates up through the `stream_query()` generator unhandled. FastAPI
closes the HTTP response body cleanly. No `error` or `done` SSE event is sent. The
client never receives `done`, so `internalAbort` is never called, and
`fetchEventSource` may attempt to reconnect and re-submit the query as a new agent
session.

**What the user experiences:**
The streaming indicator keeps spinning, or the query silently restarts from the
beginning — potentially consuming additional API quota.

**Current mitigation:**
Rate-limit hits during `chat()` are retried up to three times (15 s → 30 s → 60 s)
before the exception is raised, so this path is only reached after ~105 s of
retrying. In practice this is rare.

**Fix direction:**
Wrap the tool-calling loop in `stream_query()` in a `try/except`. On any unhandled
exception, yield an `error` SSE event followed by a `done` event before re-raising
(or returning), so the client always terminates cleanly and `fetchEventSource` does
not reconnect.

---
