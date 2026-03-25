# Bug Log

Tracks bugs found during development, their root causes, and the fixes applied.

---

## BUG-041 — SSE streaming shows "session expired" instead of auto-refreshing token

**Status:** Fixed
**Discovered:** March 2026 — user had to refresh the page after ~1 hour idle before sending a follow-up query.

**Symptom:** After an hour of inactivity the Cognito access token expires. The next query attempt showed "Your session has expired. Please refresh the page to continue." in the chat. The user had to manually refresh.

**Root cause:** BUG-039 added a custom `onSseOpen` handler that correctly detected 401/403 responses, but threw a user-facing error instead of attempting a token refresh. The axios interceptor in `client.ts` already had one-shot retry logic (force-refresh + retry), but the SSE streaming path bypasses axios entirely and had no equivalent.

**Fix:** `query/frontend/src/api/streaming.ts`:
- `onSseOpen` now throws a sentinel `TokenExpiredError` (not a user-facing message) on 401/403.
- New `streamWithRetry()` wraps both `streamQuery` and `streamAgentQuery`. On `TokenExpiredError`, it force-refreshes the Cognito session via `fetchAuthSession({ forceRefresh: true })` and retries once with the new token. Only redirects to login if the refresh token itself is expired (30-day default).

---

## BUG-040 — Last Q&A turns missing from PDF/Word export (token expired during long stream)

**Status:** Fixed
**Discovered:** March 2026, reported by lawyer — exported a 10-turn conversation; last 2 Q&A not in PDF or Word. Confirmed missing from DB.

**Symptom:** After a conversation with ~10 Q&A turns, exporting to PDF or Word omitted the last 2 exchanges. The answers were visible in the UI. No error was shown to the user. Verified the missing turns were not in `conversation_messages` in the database.

**Root cause:** Deep/Analytical queries can stream for several minutes. The SSE connection is established with a valid Cognito token and stays alive for the duration — but the token's 1-hour TTL can expire while the stream is still running. The stream itself completes fine (the connection is already open). However, when `onDone` fires and the frontend calls `appendMessage` to save the turn, that is a new HTTP POST that needs to be authenticated. The axios request interceptor called `getAccessToken()`, which — before the BUG-039 fix — had no expiry check and returned the now-expired token. The backend rejected it with 401. The axios response interceptor redirected the page to the landing page (`window.location.href = ...`). The turn was never saved to DB, but the answer remained visible in the UI (React state / sessionStorage) until the page navigation completed. After re-login the conversation was loaded from DB, which was missing the unsaved turns.

Note: the turns queries were 30–60 seconds apart, so concurrent `turn_index` collision (the original hypothesis) was not the actual cause. `FOR UPDATE` on the `SELECT message_count` in `append_message` is retained as a correct defensive measure against rapid submissions but did not fix this incident.

**Fix:**
- `query/frontend/src/api/client.ts`: Updated the 401 response interceptor to attempt a token force-refresh (`fetchAuthSession({ forceRefresh: true })`) and retry the original request once before redirecting to the login page. This means a `appendMessage` POST that 401s due to an expired token is transparently retried with a fresh token rather than silently losing the turn.
- `query/frontend/src/hooks/useConversation.ts`: Changed `catch {}` to `catch (err) { console.warn(...) }` so any future save failures are visible in browser DevTools.
- `query/conversation_service.py`: `FOR UPDATE` on `SELECT message_count` retained — prevents a genuine (different) bug if the user submits a second query the instant the first finishes.

---

## BUG-039 — "Expected content-type" error after ~1 hour of inactivity

**Status:** Fixed
**Discovered:** March 2026, reported by lawyer — returned from lunch and got an error on next query.

**Symptom:** After approximately 1 hour of inactivity, submitting a new query showed a cryptic error in the chat bubble: "Expected content-type to be text/event-stream, Actual: application/json". Page refresh resolved it immediately.

**Root cause:** Two compounding issues:

1. **Amplify v6 stale session**: After ~1 hour the Cognito access token expires. Amplify's `fetchAuthSession()` should auto-refresh, but during long idle periods (laptop sleep, browser throttling inactive tabs) the in-memory session can be stale and `fetchAuthSession()` sometimes returns the expired token rather than refreshing it. The backend then returns HTTP 401 (`Content-Type: application/json`).

2. **`fetchEventSource` swallowed the 401**: The library's `defaultOnOpen` handler checks only `Content-Type`, not `response.ok`. So a 401 response with `application/json` throws `"Expected content-type to be text/event-stream, Actual: application/json"` — which is technically correct but completely opaque to the user. They saw "Expected content-type..." which reads like "content expected".

**Fix:**
- `query/frontend/src/auth/getAccessToken.ts`: After Amplify returns a token, inspect its `exp` claim. If it's already expired, call `fetchAuthSession({ forceRefresh: true })` before using it — so we never send a token the backend will reject.
- `query/frontend/src/api/streaming.ts`: Replaced the default `onopen` with a custom `onSseOpen` handler used by both `streamQuery` and `streamAgentQuery`. The handler checks for 401/403 first and throws `"Your session has expired. Please refresh the page to continue."`, then falls through to the original content-type check for any other unexpected response.

---

## BUG-038 — Agent crashes with "Invalid tool choice" on max-turns forced finish_research

**Status:** Fixed
**Discovered:** March 2026, prod error log — Analytical tier after 8 tool calls.

**Symptom:** In Analytical mode, after reaching max_turns (8), the forced-synthesis call raised:
```
ExceptionGroup: unhandled errors in a TaskGroup
Exception: Invalid tool choice, tool_choice={'type': 'tool', 'name': 'finish_research'}.
Please ensure tool_choice follows the OpenAI spec
```
The max-turns warning appeared in the UI, then the response spun indefinitely with no tokens emitted.

**Root cause:** The forced-`finish_research` call added in this branch used `tool_choice={"type": "tool", "name": "finish_research"}` — the Anthropic-native format for forcing a specific tool. LiteLLM's `validate_chat_completion_tool_choice` validates against the OpenAI spec and correctly rejects this format. The correct OpenAI format is `{"type": "function", "function": {"name": "finish_research"}}`.

**Fix (`query/agent_service.py`):**
- Changed both `tool_choice={"type": "tool", "name": "finish_research"}` calls (one in `query()`, one in `stream_query()`) to `tool_choice={"type": "function", "function": {"name": "finish_research"}}`.

---

## BUG-037 — Textarea disabled after switching to a document-scoped conversation
**Status:** Fixed
**Discovered:** March 2026, QA testing of bundle versioning — switching between conversations.

**Symptom:** After clicking a conversation in the sidebar, the query textarea became non-clickable (disabled). Only affected conversations scoped to individual documents (not a bundle).

**Root cause:** `MainArea.tsx` computed `isReadOnly = messages.length > 0 && activeConversationBundleId === null`. The intent was to detect conversations whose bundle had been deleted. But document-scoped conversations (scoped to individual document IDs, not a bundle) also have `bundle_id = null` in the DB — so switching to any document-scoped conversation with messages immediately set `isReadOnly = true` and disabled the textarea and the read-only banner appeared too.

**Fix (`MainArea.tsx`, `ConversationThread.tsx`, `App.tsx` MobileLayout):**
- Changed `isReadOnly` to `scope === null && messages.length > 0`. The `scope` state is only null when no documents are available at all (bundle deleted with no fallback document_ids), not merely because the conversation is document-scoped.
- Added `isReadOnly` prop to `ConversationThread` so the "source documents removed" banner uses the same corrected condition.

---

## BUG-036 — Agent passes document_id as `bundle_id` in tool args, returning 0 excerpts
**Status:** Fixed
**Discovered:** March 2026, QA testing of bundle versioning — cross-document query with two documents selected.

**Symptom:** Agent returned "Agent reached the maximum number of reasoning steps" with 0 excerpts. Logs showed `HybridRetriever: bundle '<document_id>' has no member documents`. The master document's ID (`85fbb155-...`) was being used as a `bundle_id` in the `query_documents` tool call.

**Root cause:** With `document_ids` scope (no bundle), the Haiku model called `query_documents(bundle_id='<master_doc_id>')` — confusing the master document's ID with a bundle ID. The request-level scope (`document_ids`) was correctly set, but `_execute_tool` unconditionally trusted any `bundle_id` present in the tool arguments, overriding the request scope. `get_bundle_document_ids` found no bundle with that ID, logged "has no member documents", and returned empty results.

**Fix (`query/agent_service.py`):**
- Added a `get_bundle()` validation check before trusting `tool_bundle_id` in `_execute_tool`.
- If the ID doesn't resolve to a real bundle, logs a warning and falls back to the request-level scope (`bundle_id` / `document_ids` / `document_id` from the original request).

---

## BUG-035 — AttributeError on `doc.role` when querying with document_ids scope
**Status:** Fixed
**Discovered:** March 2026, QA testing of bundle versioning — query 3 with two documents selected.

**Symptom:** `AttributeError: 'DocumentRecord' object has no attribute 'role'` crash in `agent_service.py:_build_scope_context` whenever a query was issued with an explicit `document_ids` list or with `@mentioned` documents.

**Root cause:** `_build_scope_context` in `query/agent_service.py` accessed `doc.role` and `doc.description` on `DocumentRecord` objects in the `document_ids` and `mentioned_document_ids` branches. These fields were removed from `DocumentRecord` when the schema migrated to many-to-many bundle membership (role/description now live on `BundleDocumentEntry`, not the document itself). The `bundle_id` branch was unaffected because it iterates `bundle.documents` which are `BundleDocumentEntry` objects.

**Fix (`query/agent_service.py`):**
- Removed the `doc.role` and `doc.description` lookups from the `document_ids` and `mentioned_document_ids` branches of `_build_scope_context`.
- These branches now emit only filename and document_id — role context is not available outside a single-bundle scope and is not needed for the agent's document enumeration hint.

---

## BUG-034 — Section doc-page range reversed for multi-digit page labels
**Status:** Fixed
**Discovered:** March 2026, real-DB test suite for `tool_get_document_sections`.

**Symptom:** When a section spans doc pages "3"–"13", the section outline showed "13–3" instead of "3–13". The displayed doc page range was backwards.

**Root cause:** `_sections_from_chunks` in `shared/db/vector_store.py` compared doc page labels using Python string comparison (`<`, `>`). String comparison is lexicographic, so `"13" < "3"` evaluates to `True` (because `"1" < "3"`). This caused the later-arriving chunk with page "13" to be treated as the *start* of the range and the earlier chunk with page "3" as the *end*.

**Fix (`shared/db/vector_store.py`):**
- Added module-level helper `_doc_page_lt(a, b)` that tries `int(a) < int(b)` first (works for "3" < "13") and falls back to lexicographic comparison for non-numeric labels (Roman numerals, appendix letters like "A-1").
- Replaced the two `doc_pages[0] < sec["start_doc_page"]` / `doc_pages[-1] > sec["end_doc_page"]` comparisons with `_doc_page_lt()` calls.

---

## BUG-018 — ECS deployment stuck: Alembic `ADD COLUMN` deadlocked by rolling-deploy connection pools
**Status:** Fixed
**Discovered:** March 2026, post-merge deployment of PR #99 (`feat/regulatory-programs`).

**Symptom:** After merging, both `sip-query-service` and `sip-ingestion-service` tasks cycled indefinitely. New tasks started, failed ELB health checks, and were killed by ECS with exit code 137 (SIGKILL). CloudWatch logs showed startup stopping at:
```
INFO  [alembic.runtime.migration] Running upgrade c3d4e5f6a7b8 -> 4b05dc41c979, add_program_to_bundles
```
The `bundles` table was fully locked — no connections from outside could read or write it. The query and ingestion services were stuck unable to complete startup.

**Root cause:** `ADD COLUMN` in PostgreSQL requires an `ACCESS EXCLUSIVE` lock, which conflicts with *all* transaction types including idle connections holding an open `BEGIN`. During ECS rolling deployment:
1. New tasks start while old tasks are still running
2. New tasks run `alembic upgrade head` at startup; the migration includes `ADD COLUMN bundles.program` then `UPDATE bundles SET program = 'regional_haze'`
3. `ADD COLUMN` tries to acquire `ACCESS EXCLUSIVE` on `bundles`
4. Old tasks have psycopg2 connection pools; psycopg2 issues implicit `BEGIN` on first query and can leave connections **idle-in-transaction** between requests
5. `ADD COLUMN` queues behind those open transactions and cannot proceed
6. Once `ACCESS EXCLUSIVE` is queued, PostgreSQL queues all subsequent lock requests behind it — including the old task's own health check read paths
7. New task startup never completes → ELB health check times out → ECS kills container → retry loop

Additionally, the migration placed a `UPDATE bundles SET program = ... WHERE program IS NULL` backfill *inside* the migration (in `upgrade()`), which held the lock slightly longer than necessary. Even with only 3 rows, the pattern violates the project rule against in-migration backfills.

**Fix — manual recovery:**
- Identified old query task (`65b1d522...`) as the primary lock holder via `aws ecs describe-tasks`
- Stopped it explicitly: `aws ecs stop-task --cluster sip-cluster --task <arn> --reason "Blocking Alembic migration lock"`
- Old ingestion task (`38ed9377...`) was stopped first but the query task (also running old image) continued holding connections
- Once old tasks were stopped and connection pools drained, new tasks acquired the lock, migration completed, services came healthy

**Fix — prevention:**
- Added `migrate-db` job to `deploy-query.yml` and `deploy-ingestion.yml` that runs `alembic upgrade head` as a one-off Fargate task *before* updating ECS services. At that point, old tasks are still running but the migration window is short. After the migration completes, new ECS tasks see `alembic_version` already at head and skip it entirely.
- Never include backfill `UPDATE` statements inside `upgrade()` — do them manually after deployment. See CLAUDE.md migration rules.

---

## BUG-017 — Standalone footnote blocks silently discarded during PDF parsing
**Status:** Fixed
**Discovered:** March 2026, code review of `_is_marginal_text` logic.

**Symptom:** Legal footnotes in SIP documents (e.g. "¹ See 40 CFR § 51.308(d)(1)(ii)...", "² The facility's actual emissions for the baseline period were...") were completely absent from parsed output and therefore never embedded or retrievable. Queries about footnoted regulatory citations returned no results.

**Root cause:** `_is_marginal_text` conflated two distinct block types under a single "skip" branch:
1. Running headers/footers (position band — top/bottom 12% of page) — correctly noise
2. Standalone footnote blocks (dominant font size < 9pt, not in margin band) — substantive legal content

Both were silently dropped with `continue`. Signal 2 — the small-text check — was originally intended as a tiebreaker for junk, but SIP documents routinely place numbered legal footnotes in small text below the main body. These blocks contain regulatory citations (CFR sections, guidance documents, case law references) that lawyers need.

**Fix (`ingestion/pdf_parser.py`):**
- Split `_is_marginal_text` into two focused predicates:
  - `_is_running_header_footer` — position-band check only; blocks in the top/bottom 12% are discarded (unchanged behavior)
  - `_is_footnote_block` — small-text dominance check (>50% of characters < 9pt), but explicitly returns `False` for margin-band blocks to avoid double-counting
- In `_parse_page`, running headers/footers are still skipped; footnote blocks are buffered in `pending_footnotes` instead of discarded
- After the block loop, buffered footnotes are joined and appended to the last text body block on the page as `"\n\nFootnotes: <text>"` — this keeps them in context with the content they annotate without creating isolated low-signal chunks
- If a page has no body block (e.g. a full-page figure), buffered footnotes are dropped — they have no anchor context

**Tests (`tests/test_pdf_parser.py`):**
- `TestIsMarginalText` replaced by `TestIsRunningHeaderFooter` and `TestIsFootnoteBlock` — all prior coverage preserved
- New `TestFootnoteAppending` with 4 integration tests against the Hawaii SIP:
  - Asserts at least one footnote is captured (fails if feature is broken)
  - Verifies body text precedes the `Footnotes:` separator (not a standalone fragment)
  - Verifies page numbers are unaffected by footnote appending
  - Verifies no orphan footnote-only blocks exist

---

## BUG-016 — PDF text highlight disappears or never appears after citation click
**Status:** Fixed
**Discovered:** Local dev testing (March 2026), Appendix P / TSD document.

**Symptom:** Clicking a citation badge opened the PDF viewer and navigated to the correct page, but no yellow highlight appeared over the cited passage. Three distinct failure modes were observed for the same document:
1. Compound words with embedded hyphens (e.g. "DOH-CAB") were never found and never highlighted.
2. Citations whose text was on the *last* page of a multi-page chunk (e.g. page 377 of a [376, 377] chunk) scrolled to the first page (376) but showed no highlight.
3. The highlight appeared briefly then immediately disappeared.

**Root causes:**

**(A) Double-space in accumulation buffer (compound-word hyphens):** PDF.js delivers hyphenated compound words like "DOH-CAB" as three separate text items: `"DOH"`, `"-"`, `"CAB"`. The accumulation logic in `textHighlighter` normalized each item with `normalizeForSearch` before appending. Isolated punctuation like `"-"` normalizes to `""` (empty string), but the code still appended `" " + ""`, creating a double space in the accumulated text (`"hawaii doh  cab"`). The `indexOf("hawaii doh cab")` search never matched.

**(B) Scroll-correction fired too early (async text layers):** When a chunk spans multiple pages, the viewer initially scrolls to the first page. A `requestAnimationFrame` callback was supposed to detect which page the highlight landed on (via `highlightPageRef`) and scroll there. But PDF.js loads text layers asynchronously — the rAF fired before the text layer was delivered, so `highlightPageRef` was still -1 and no scroll happened. The highlight was applied to page 377 (correct), but the viewer stayed on page 376 and the user never saw it.

**(C) `customTextRenderer` instability erased marks:** The scroll-correction was refactored to use React state (`setHighlightFoundPage`) so it fires reactively when the text layer finds the match. But calling `setState` triggered a React re-render, which created a new inline `customTextRenderer` arrow function. PDF.js sees the new prop reference and re-runs the text layer. The closure's `isDone = true` flag causes all items to return unhighlighted, erasing the `<mark>` tags.

**Fix (`query/frontend/src/components/pdf/PdfViewer.tsx`):**
- **(A)** Added `if (normalizedItem)` guard before appending to `accumulatedText` — empty-normalized items are skipped entirely, preventing double-space gaps.
- **(A)** Added `normalizeForSearch()` (strips all non-alphanumeric chars) applied to both the search target and the accumulation buffer, so punctuation spacing differences between PyMuPDF output and PDF.js text items don't prevent `indexOf` from matching.
- **(A)** Expanded `normalizeForMatch()` with ligature substitutions (ﬁ→fi, ﬂ→fl, etc.) and non-breaking hyphen (U+2011) normalization.
- **(B/C)** Replaced `highlightPageRef` (a ref) with `highlightFoundPage` (React state). `setHighlightFoundPage` is called from inside the async text-layer callback when the match is found, triggering a correctly-timed reactive scroll.
- **(C)** Memoized `customTextRenderer` callbacks in a stable `Map<number, fn>` (`textRenderers` useMemo, keyed by `textHighlighter` and `pageNumbers`). PDF.js receives the same function reference across scroll-correction re-renders and does not re-run the text layer, preserving the `<mark>` tags.

---

## BUG-014 — Citation badges render as raw text when section title contains `]`
**Status:** Fixed
**Discovered:** Local dev testing on `fix/anchor-first-citation-preprocessing` branch (March 2026).

**Symptom:** In production-like queries, inline citation badges did not render — they appeared as raw text like `[p. 376–377 · TSD for CSP No. 0235-01-C]](#source-2)` instead of clickable blue/amber badges.

**Root cause:** The LLM cites using `[Excerpt N]` as instructed (no `(#source-N)` in raw text). The frontend's Pass 2 in `preprocessAnswer` replaces each `[Excerpt N]` with `buildExcerptLink(N, allSources)`. If `source.section_title` contains `]` (e.g. a PDF section heading extracted as `"[TSD for CSP No. 0235-01-C]"`), `buildExcerptLink` produced `[p. 376–377 · [TSD for CSP No. 0235-01-C]](#source-2)`. The `]` inside the title terminated the markdown label bracket early, creating the double-bracket pattern `]](#source-N)`. React-markdown (CommonMark) cannot parse this as a link, so it rendered as raw text.

The previous Pass 1.5 fallback ran *before* Pass 2 and so had nothing to act on.

**Fix (`query/frontend/src/lib/citationPreprocess.ts`):**
- `buildExcerptLink`: strip `[` and `]` from the label before constructing the markdown link, preventing malformed labels at the source.
- Renamed Pass 1.5 → Pass 6 and moved it to after Pass 5 (`resolveBareCitations`), so it runs after all `buildExcerptLink` calls and catches any `]]` that slip through the sanitizer.

---

## BUG-015 — Login redirect loop: ingestion/query frontends couldn't return to themselves after auth
**Status:** Fixed
**Discovered:** Local dev testing (March 2026).

**Symptom:** Navigating to the ingestion frontend (port 5174) redirected to the accounts/landing frontend (port 5175) for login. After login, the user was not redirected back to the ingestion frontend — they stayed on the landing page.

**Root cause:** The redirect URL was constructed as `${LANDING_URL}#/login?redirect=<encoded-url>`, placing the `redirect` query parameter *inside* the hash fragment. The accounts frontend uses hash-based routing via `useHashRoute`, which does an exact match on the hash value. `#/login?redirect=...` does not match `/login`, so the hash router fell through to the landing page view instead of the login view. The `LoginPage` reads `redirect` from `window.location.search` (the regular query string), which was empty — so even if login had loaded, there was no URL to redirect back to.

**Fix:** Changed all redirect URL constructions from `${LANDING_URL}#/login?redirect=<url>` to `${LANDING_URL}?redirect=<url>#/login` — the `redirect` param goes in the regular query string, and the hash is just `#/login`, which `useHashRoute` matches correctly.

Files changed: `ingestion/frontend/src/App.tsx`, `ingestion/frontend/src/api/client.ts`, `query/frontend/src/api/client.ts`, `query/frontend/src/hooks/useAuth.ts`.

---

## BUG-033 — psycopg2 connection stuck in failed transaction state after any query error
**Status:** Fixed
**Discovered:** March 2026, production outage after TOC viewer deployment

**Symptom:** Both the query and ingestion services became permanently unable to serve document listing requests after a deployment. Requests returned HTTP 500 with `psycopg2.errors.InFailedSqlTransaction: current transaction is aborted, commands ignored until end of transaction block`. The services recovered briefly on container restart, then failed again within seconds.

**Root cause:** `PGVectorStore._ensure_connection()` pings the database with `SELECT 1` to detect dead connections and reconnects on `psycopg2.OperationalError`. However, when any query fails (e.g. a write hitting an unexpected error), psycopg2 puts the connection into an aborted transaction state. Subsequent queries on that connection raise `InFailedSqlTransaction`, which is a `DatabaseError` — not an `OperationalError` — so the reconnect handler never fired. The connection stayed permanently broken until the container restarted.

**Fix:** Added a `except psycopg2.DatabaseError` branch in `_ensure_connection()` that calls `self._db.rollback()` to clear the aborted transaction state, allowing subsequent queries to proceed normally.

**Files changed:** `shared/db/vector_store.py`

---

## BUG-032 — Ingestion service did not run Alembic migrations on startup
**Status:** Fixed
**Discovered:** March 2026, production outage after TOC viewer deployment

**Symptom:** After the TOC viewer PR added an Alembic migration (`ADD COLUMN toc JSONB`), the ingestion UI hung indefinitely on "loading documents". The query service deployed and worked, but the ingestion service did not.

**Root cause:** `query/main.py` had always run `alembic upgrade head` in its lifespan since the PostgreSQL migration. `ingestion/main.py` never had this call — it was missed when the pattern was first established. The query service applied the migration on startup, so the `toc` column existed, but any ingestion service code that referenced the new column was already deployed and running against a schema that matched. The hang was caused by a cascading failure (see BUG-033) triggered by the schema mismatch during the rollout window.

**Fix:** Added `alembic upgrade head` call at the top of `ingestion/main.py`'s lifespan, identical to the pattern in `query/main.py`. Both services now apply any pending migrations before initialising their DB connections.

**Files changed:** `ingestion/main.py`

---

## BUG-030 — Abbreviations not extracted from two-column-layout PDFs (Oklahoma RH SIP PP2)
**Status:** Fixed
**Discovered:** March 2026, manual inspection of EPA-R06-OAR-2022-0736-0002 document

**Symptom:** `abbreviations` field was empty after ingesting the Oklahoma Regional Haze SIP Planning Period 2 document, despite a clearly visible "Acronyms and Abbreviations" section on pages 2–3.

**Root cause:** Three compounding failures in `ingestion/pdf_parser.py`:

1. **Detection — useless embedded TOC.** The PDF's embedded TOC has only 2 entries (`"Oklahoma Regional Haze..."` → page 1, `"RH_PP2"` → page 2). This sets `use_toc=True`, so `current_section` stays `"RH_PP2"` for all 55 pages. No block ever gets `section_title` containing `"abbreviation"` or `"acronym"`.

2. **Detection — abbreviation section embedded mid-block.** The abbreviation list is in a two-column layout (left column: list of tables/figures, right column: acronym list). PyMuPDF collapses both columns into a single fitz text block. The block's first line is "Figure 3-2: IMPROVE Daily Light Extinction…", not "Acronyms and Abbreviations". Neither the `section_title` check nor the first-line check fires.

3. **Parsing — unhandled alternating-line / space-joined format.** `_extract_block_text` joins all lines with spaces (no newlines in `block.text`). The two-column collapse produces space-joined alternating token pairs — `"AOI Area-of-influence CenSARA Central States..."` — with no separator characters (–, -, :) and no leading line numbers. None of Strategies 1–3 handled this format. Additionally, subscript/superscript notation (`NOx`, `SO2`, `Mm-1`) was split into separate font spans by PyMuPDF and joined with spaces (`"NO x"`, `"SO 2"`, `"Mm -1"`), preventing correct abbreviation boundary detection.

**Fix:** `ingestion/pdf_parser.py`
- **Detection Path 3:** Added `_ABBREV_HEADING_RE` — a regex that scans TEXT block content for a standalone abbreviation heading phrase (e.g. "Acronyms and Abbreviations") and extracts the tail after it. Handles the mid-block case where the heading appears after unrelated content.
- **Strategy 4:** Token-scanning approach for space-joined multi-entry blocks. Identifies abbreviation boundaries by scanning for acronym-shaped tokens (all-caps, internal-caps like `CenSARA`/`MIDs`/`NOx`, or unit-style like `Mm-1`). Everything between two consecutive abbreviation tokens is the definition.
- **Subscript merge:** Pre-processing step in Strategy 4 merges short (1–3 char) lowercase/digit tokens that were split from their parent abbreviation token by PyMuPDF's span boundaries, guarded by a word-boundary regex and an upstream length limit of 7 chars to avoid merging real definition words like "Department of".
- **Strategy 3 guard:** Added `len(text.strip()) <= 150` condition alongside the existing `"\n" not in text` check so that long multi-entry space-joined texts fall through to Strategy 4 instead of being misparsed as a single entry.

**Result:** 15 of 17 abbreviations extracted (URP, WMWA, WRAP remain on page 4 in a block mixed with Executive Summary body text — see BUG-031 for the section-title issue that affects that block's classification).

**Files changed:** `ingestion/pdf_parser.py`, `tests/test_pdf_parser.py`

---

## BUG-031 — Section titles wrong throughout documents with non-bold section headers
**Status:** Fixed
**Discovered:** March 2026, inspection of EPA-R06-OAR-2022-0736-0002 during BUG-030 investigation

**Symptom:** All chunks in the Oklahoma RH SIP PP2 document have `section_title = "RH_PP2"` (from a useless TOC entry at page 2). Section headers like "Executive Summary", "1. Visibility — Clean Air Act Goals", etc. are not detected. The agent's `get_document_sections` tool returns essentially one section covering the entire document.

**Root cause:** The document's section headers use 12pt non-bold font against 11pt body text (ratio 1.09×). `_is_header` in `pdf_parser.py` requires **both** `size >= header_min_size` (body × 1.15 = 12.65pt) **and** the bold flag. 12pt < 12.65pt threshold → every section header in this document is missed. Additionally, `use_toc=True` (the embedded TOC has 2 entries, even though they cover only pages 1–2 of 55) suppresses the in-page header detection path entirely — when `use_toc=True`, `_is_header` still runs but detected headers do not update `current_section` (line 573: `if not use_toc:`).

**Fix:** Replaced brittle heuristic-only TOC and abbreviation extraction with LLM-powered extraction using Haiku (`model_light`), keeping heuristics as fallback:

1. **TOC coverage threshold** (`MIN_TOC_COVERAGE = 0.10`): embedded PDF TOC must cover ≥10% of pages to be used. 2/55 = 3.6% → `use_toc=False` for this document, so the embedded TOC no longer suppresses header detection.

2. **LLM-based text TOC extraction**: when the embedded TOC fails the coverage check, `_extract_toc_with_llm()` scans the first 10 pages for a "Table of Contents" heading, sends the page text to Haiku, and parses the structured JSON response into a section map. The doc page numbers from the TOC are mapped to PDF page numbers via a footer pre-scan (`_build_doc_to_pdf_page_map()`).

3. **LLM-based abbreviation extraction**: Haiku is now the primary path for abbreviation extraction. `_find_abbreviation_blocks()` identifies candidate blocks (same 3 detection paths as before), `_extract_abbreviations_with_llm()` sends them to Haiku, and the heuristic strategies remain as fallback when the LLM is unavailable.

4. **Enhanced `_extract_doc_page_number`**: now handles "Page N" and "- N -" footer formats in addition to standalone integers. This fixes doc page number extraction for this document (was returning `None` for all pages).

**Files changed:** `ingestion/pdf_parser.py`, `shared/cost/tracker.py`, `tests/test_pdf_parser.py`

---

## BUG-026 — BM25 keyword index has race condition and stale-index problem under concurrent ingestion
**Status:** Fixed
**Discovered:** Architecture review during ingestion UI overhaul planning (March 2026)

**Symptom (race condition):** When two Celery workers ingest documents concurrently, each worker loads the pickle, appends its chunks, and saves. The last writer wins, silently discarding the other worker's additions. The keyword index ends up missing chunks from all but one of the concurrent jobs.

**Symptom (stale index):** The query service rebuilds BM25 from PostgreSQL only at startup. Any document ingested while the query service is running is invisible to keyword search until the service restarts.

**Root cause:** The keyword index (`BM25Index`, `rank_bm25` + pickle) lived outside the database. It was a file on disk that multiple processes read-modify-wrote without locking. There was no mechanism to notify the query service of new ingestion events without a restart.

**Fix:** Replaced `BM25Index` entirely with PostgreSQL full-text search (`tsvector` generated column + GIN index + `ts_rank_cd`). A `GENERATED ALWAYS AS (to_tsvector('english', text)) STORED` column is maintained automatically by PostgreSQL on every INSERT/UPDATE — no application code, no file, no race condition possible. Results are always in sync. Added `fts_search()` to `PGVectorStore`; swapped the `bm25_index.search()` call in `HybridRetriever` for `vector_store.fts_search()`.

Files changed: `shared/db/bm25_index.py` (deleted), `shared/db/vector_store.py`, `query/retriever.py`, `query/main.py`, `ingestion/ingestion_service.py`, `ingestion/tasks.py`, `ingestion/main.py`, plus all test files that mocked `BM25Index`. New Alembic migration: `alembic/versions/20260310_d1e2f3a4b5c6_add_fts_to_chunks.py`.

---

## BUG-025 — Redis idle connections drop after long inactivity, breaking uploads and task dispatch
**Status:** Fixed
**Discovered:** Sentry alert + 504 errors during production ingestion (March 2026)

**Symptom:** After the ingestion service and Celery worker had been idle for ~2.5 hours, document uploads returned HTTP 504 and the worker stopped picking up new tasks. Sentry logged `celery.backends.redis` "Connection to Redis lost" errors (retries 0/20, 1/20, 2/20) roughly 2 minutes apart.

**Root cause:** AWS VPC silently drops idle TCP connections. Both the Celery worker and the ingestion API held Redis connections that went idle during the quiet period. The worker's broker connection died, so it never received the queued task (no worker logs after startup). The ingestion API's direct Redis client (`_get_redis()`) also had a dead connection — when a new upload arrived and `.delay()` tried to use it, the call hung until the ALB hit its 60-second timeout and returned 504. Neither client had keepalive or health-check configured.

**Fix:**
- `ingestion/celery_app.py`: Added `socket_keepalive=True`, `health_check_interval=30`, and `socket_connect_timeout=30` to both `broker_transport_options` and `result_backend_transport_options`. Health checks send a PING every 30 s on idle connections; TCP keepalive handles the broker's BLPOP connection at the kernel level.
- `ingestion/api/documents_api.py`: Added `socket_keepalive=True` and `health_check_interval=30` to the lazily-initialised `_redis_client` so the ingestion API's direct Redis connection stays alive between uploads.

---

## BUG-024 — Alembic migrations crash at startup in Docker: "No 'script_location' key found"
**Status:** Fixed
**Discovered:** Sentry alert — `CommandError` in `query.main` lifespan at startup
**Symptom:** Query service failed to start with `alembic.exceptions.CommandError: No 'script_location' key found in configuration.`
**Root cause:** `Dockerfile.query` was missing `COPY alembic.ini` and `COPY alembic/` instructions. The query service lifespan runs Alembic migrations on startup via `AlembicConfig(str(Path(__file__).parent.parent / "alembic.ini"))`. In Docker the resolved path `/app/alembic.ini` didn't exist; `SafeConfigParser.read()` silently ignores missing files, leaving the config empty — so `alembic_command.upgrade()` couldn't find `script_location`.
**Fix:** Added `COPY alembic.ini ./` and `COPY alembic/ ./alembic/` to `Dockerfile.query` runtime stage.

---

## BUG-023 — Voyage embedding fails on large documents with batch token limit exceeded
**Status:** Fixed
**Discovered:** Ingestion of 800+ page appendix — embedding step failed with Voyage API error: "The max allowed tokens per submitted batch is 120000. Your batch has 128398 tokens after truncation."
**Symptom:** Upload fails during embedding after entity extraction completes successfully.
**Root cause:** `VoyageEmbedder.embed_chunks()` batched by text count only (max 128 per request). For large documents with long legal chunks, a batch of 128 texts can easily exceed Voyage's 120,000-token-per-batch limit.
**Fix (v1 — insufficient):** Replaced fixed-count batching with token-aware batching in `shared/embedder/embedder.py`. Added `_MAX_BATCH_TOKENS = 100_000` constant (20k headroom below the 120k hard limit). Before appending each chunk to the current batch, estimates its token count as `len(text) // 4` and flushes the batch if adding it would exceed either the text count limit or the token limit.
**Recurrence:** Appendix P ingestion failed with "batch has 122805 tokens after truncation." The v1 fix's `// 4` token estimate was still too optimistic — legal text dense with numbers, table data, and citations tokenizes at roughly 3 chars/token, not 4. The 100k threshold also gave too little headroom.
**Fix (v2):** Changed estimate to `len(text) // 3` and lowered `_MAX_BATCH_TOKENS` to `80_000`. Combined, this gives ~40k real headroom below Voyage's 120k limit. Fixed in `shared/embedder/embedder.py`.

---

## BUG-022 — PDF viewer shows "Failed to load PDF." in production
**Status:** Fixed
**Discovered:** Production — clicking a citation opened the PDF viewer panel but showed "Failed to load PDF." instead of rendering the document.
**Symptom:** PDF viewer always fails in production; works fine locally without `APP_PASSWORD` set.
**Root cause:** `react-pdf`'s `Document` component fetches the PDF URL directly using its own internal `fetch`, bypassing the axios client interceptor that attaches the `Authorization: Bearer` header. The `GET /api/documents/{id}/file` endpoint is protected by JWT auth. In production (where `APP_PASSWORD` is set), the unauthenticated fetch returns 401 and react-pdf renders the error slot.
**Fix:** Pass `file` as an object `{ url, httpHeaders }` instead of a plain string to `Document` in `PdfViewer.tsx`, injecting the token from localStorage into the request headers directly.

---

## BUG-021 — Login button does nothing; app only loads after page refresh
**Status:** Fixed
**Discovered:** Local testing — entering the correct password and clicking Sign In appeared to do nothing; the app only became accessible after a manual page refresh.
**Symptom:** No navigation after successful login. No error shown. Refreshing immediately loaded the app correctly.
**Root cause:** `App` and `LoginPage` each called `useAuth()` independently, creating two separate React state instances. When `LoginPage`'s `login()` set the token in its own state and wrote it to localStorage, `App`'s `isAuthenticated` remained `false` — `App` never re-rendered because it had no knowledge of the state change. The refresh worked because on reload, `App` read the token from localStorage and started as authenticated.
**Fix:** `App` now owns the single `useAuth()` call and passes `login`, `error`, and `isLoading` as props to `LoginPage`. `LoginPage` no longer calls `useAuth()` directly. Fixed in both `query/frontend/src/` and `ingestion/frontend/src/`.

---

## BUG-020 — Entire pages silently dropped when body text contains inline footnote superscripts
**Status:** Fixed
**Discovered:** EPA-R10-OAR-2023-0348-0091 RTC document — agent reported it could not find Responses G.5 and G.6 despite the content being present in the PDF.
**Symptom:** The agent returned "the specific pages containing those responses were not surfaced" after five searches. Direct inspection showed the chunks for pages 30–33 were empty.
**Root cause:** `_is_marginal_text` in `ingestion/pdf_parser.py` returned True if *any* span in a block had font size < 9pt. Regulatory PDFs embed inline footnote reference numbers (superscripts ⁵⁸–⁶³) and chemical subscripts (SO₂ → "2" at 8pt) as small spans inside body text blocks. One such span caused the entire block — including thousands of characters of legitimate response content — to be classified as marginal and discarded.
**Fix:** Changed the font-size check to only trigger when small text *dominates* the block (>50% of characters are <9pt), which is the signature of a standalone footnote block. Body text blocks with a few inline superscripts pass through. The position-based check (top/bottom 12% of page) remains the primary filter for running headers and footers. Fixed in `ingestion/pdf_parser.py` → `_is_marginal_text`.

---

## BUG-019 — Multi-column PDFs (Federal Register) ingested with garbled, interleaved text
**Status:** Fixed
**Discovered:** User reported that EPA final rules (Federal Register format) use a 3-column newspaper layout.
**Symptom:** Chunks would contain text interleaved from all three columns — e.g. row 1 of column 1, row 1 of column 2, row 1 of column 3 — rather than reading column 1 top-to-bottom before column 2.
**Root cause:** `_parse_page` sorted PyMuPDF blocks by `(y0, x0)`, which reads left-to-right across all columns at each vertical position. For multi-column layouts this is the wrong order.
**Fix:** Replaced the hardcoded sort with `_sort_blocks_by_reading_order()` in `ingestion/pdf_parser.py`. The method detects columns by finding gaps > 10% of page width in the distribution of block x0 values, then sorts by `(column_band, y0, x0)`. Single-column pages fall through to the original `(y0, x0)` sort unchanged. Federal Register pages have ~195pt gaps between column starts vs. a ~61pt threshold on a standard letter page, so detection is reliable.

---

## BUG-018 — Celery worker OOM-killed (SIGKILL) on large document ingestion
**Status:** Fixed
**Discovered:** Production — lawyer reported "Upload failed: Worker exited prematurely: signal 9 (SIGKILL) Job: 0" when ingesting a large SIP document.

**Symptom:** Ingestion job failed with SIGKILL. ECS Fargate sent signal 9 to the worker container mid-ingestion.

**Root cause:** Two issues combined:
1. ECS worker task definition had only 2 GB memory allocated — too low for large documents.
2. `FigureExtractor.extract_figures()` and `extract_complex_tables()` rendered **all** image pages as 2x-resolution PNGs into a `rendered` list before making any Vision API calls. For a large SIP with many image pages, all PNG buffers were alive simultaneously. At ~2–5 MB per page this could easily exceed 500 MB just for figures, stacked on top of chunking, embedding, and entity extraction memory.

**Fix:**
- ECS `sip-worker` task definition updated from 2048 MB → 4096 MB (revision :11 → :12).
- `ingestion/figure_extractor.py`: replaced the two-phase render-all/process-all loop in both `extract_figures` and `extract_complex_tables` with a batched approach (`RENDER_BATCH_SIZE = 10`). Each batch of pages is rendered, Vision calls are drained, and PNG buffers are released before the next batch is rendered. Peak PNG memory is now bounded to ~10 pages × ~5 MB ≈ 50 MB regardless of document size.

---

## BUG-017 — Document list stale after ingestion by Celery worker
**Status:** Fixed
**Discovered:** Phase 5B Step 4 smoke test — document ingested via Celery appeared in the registry file but not in the frontend document list.

**Symptom:** After a successful ingestion (Celery task returned SUCCESS), the document did not appear in `GET /api/documents` or either frontend app. The registry file on disk contained the new document.

**Root cause:** `ChromaVectorStore` loads `self._registry` from the JSON file into memory at `__init__` time. The query service's `ChromaVectorStore` instance was initialised at startup; the Celery ingestion worker runs in a separate process and writes to the same JSON file. The query service's in-memory registry never reflected those writes.

**Fix (`packages/shared/db/vector_store.py`):** `list_documents()` now calls `self._registry = self._load_registry()` at the top of the method before iterating. The registry file is small (one JSON object per document), so the per-call file read is negligible. All other methods that write to `self._registry` and call `_save_registry()` are unaffected — they operate on the ingestion worker's own instance which is always up to date.

---

## BUG-015 — Figure/table extraction fails with "extra_body: Extra inputs are not permitted"
**Status:** Fixed
**Discovered:** Phase 5 — document ingestion after litellm upgrade to 1.81.15

**Symptom:** Every page with an image (or complex table) logged `Figure extraction failed on page N: litellm.BadRequestError: AnthropicException - {"type":"error","error":{"type":"invalid_request_error","message":"extra_body: Extra inputs are not permitted"}}`. Figure and table description chunks were silently skipped.

**Root cause:** The BUG-012 fix (see below) used `extra_body={"system": [...cache_control...]}` to inject the system prompt after LiteLLM's message translation, bypassing the layer that stripped `cache_control` from vision calls. In LiteLLM 1.81.15 the behavior of `extra_body` changed: instead of merging its contents into the HTTP request body, LiteLLM now passes `extra_body` as a literal top-level key in the JSON body. Anthropic rejects any unknown top-level field.

**Fix (part 1):** Removed the `extra_body` approach entirely. `_build_vision_call_args()` now returns a messages list (not a tuple) with the system prompt as a structured content block with `cache_control` in the list. This stopped the crashes.

**Fix (part 2):** After observing that `cache_write_tokens` remained 0 in `usage.jsonl` even with the messages-list approach (LiteLLM 1.81.15 still strips `cache_control` from vision messages), switched vision calls for Anthropic models to use the `anthropic` SDK directly (`_call_anthropic_vision_direct()`), bypassing LiteLLM entirely. The `_build_vision_call_args()` / LiteLLM path is retained as a fallback for non-Anthropic models.

**Fix (part 3):** The initial SDK approach used top-level automatic caching (`cache_control={"type":"ephemeral"}` as a top-level `messages.create()` parameter). This produced `cache_write_tokens=5267, cache_read_tokens=0` on every call — all writes, no reads. Root cause: automatic caching keys on the full request including the user message, and since each page carries a unique image, every call creates a separate cache entry that no other call can read. Switched to explicit caching (`cache_control` inside the `system` content block as a list entry), which places the cache breakpoint at the end of the system text only, independent of the image that follows. All page calls sharing the same prompt now share one cache entry.

**Future:** When LiteLLM PR [BerriAI/litellm#22442](https://github.com/BerriAI/litellm/pull/22442) lands (top-level `cache_control` support), the Anthropic SDK bypass can be reverted. At that point, use `cache_control={"type":"ephemeral"}` at the LiteLLM call level so LiteLLM sets the explicit breakpoint on the system content block. The TODO comment in `_call_anthropic_vision_direct()` tracks this.

---

## BUG-016 — Figure extraction prompt below Haiku 4.5 caching minimum; no reads ever observed
**Status:** Fixed
**Discovered:** Phase 4 — investigating why figure extraction showed `cache_write_tokens=0, cache_read_tokens=0` in usage.jsonl even after BUG-015 was fixed and explicit content-block caching was in place

**Symptom:** Table extraction cached correctly (first call: `write=4463`; subsequent: `read=4463`). Figure extraction never wrote to cache (`write=0, read=0`) despite identical code in `_call_anthropic_vision_direct()` and a prompt above 4096 chars.

**Root cause:** Prompt *length in characters* ≠ token count. The figure extraction prompt was ~14,083 chars but tokenized to only ~3,765 tokens — below the 4,096-token minimum required for prompt caching on `claude-haiku-4-5` (Anthropic's stated minimum for this model). The table prompt (14,992 chars) tokenized to 4,463 tokens, which is above the threshold. The mismatch was invisible: `prompt_tokens` in usage.jsonl showed 5,270 total tokens per figure call (system prompt + page image), which looked like it should be cacheable, but the system prompt alone was only ~3,765 tokens — the image made up the rest.

Confirmed by calling the Anthropic SDK directly with both prompts and a minimal test image:
- Figure: `input=3778, write=0, read=0` — no caching
- Table: `input=13, write=4463, read=0` on call 1; `write=0, read=4463` on call 2 — caching works

**Fix:** Expanded `data/prompts/figure_extraction.txt` by ~2,380 chars (~556 tokens) with two genuinely useful new figure-type sections: "### 8. Fire and Wildfire Smoke Contribution Charts" and "### 9. Modeled Facility Visibility Impact Charts". These cover real figure types that appear in SIP documents and were absent from the original prompt. After expansion: first call `write=4321`, subsequent calls `read=4321` — explicit caching fires correctly.

---

## BUG-013 — Agent synthesis Sonnet call returns tool_calls instead of final answer
**Status:** Fixed
**Discovered:** Phase 4 — agentic query loop, post prompt-caching commit (`aa2a5ff`)

**Symptom:** After Haiku completed its evidence-gathering tool calls and the agent proceeded to synthesis, the final answer was either blank (streaming path) or a confused partial "thinking" text like "Let me search for more information…" rather than a cited answer. Users described this as the agent "going into a loop" because tool steps appeared in the UI followed by no useful output.

**Root cause:** All synthesis calls (`chat()` for the `finish_research`, no-tool-calls, and max-turns paths) passed `tools=None` to the LLM client. Anthropic's API requires tool definitions to be present whenever the message history contains assistant messages with `tool_calls`. With `litellm.modify_params=True` enabled (added earlier to suppress `UnsupportedParamsError`), LiteLLM silently re-injected the full tool definitions when it detected tool_call history — but without `tool_choice="none"`, Claude was free to call tools again. The synthesis call therefore produced tool_calls instead of a text answer. The regression was introduced when the "no tool calls" path was changed from using Haiku's answer directly to forwarding to Sonnet for citation-quality synthesis, which meant Sonnet now received tool_call history on every completion path.

Secondary issue: `agent_system_prompt.txt` listed `list_documents` as an available tool, but it was intentionally omitted from `TOOL_DEFINITIONS` — misleading text that could cause model confusion.

Third issue: `scripts/debug_agent.py` had a stale document ID that no longer existed in ChromaDB (all queries returned 0 results), masking what the actual synthesis bug looked like on real data. On Windows, the `→` character in log messages caused a `UnicodeEncodeError` that crashed the script before completing.

**Fix (`app/query/agent_service.py`, `app/query/llm.py`, `data/prompts/agent_system_prompt.txt`, `scripts/debug_agent.py`):**
- Changed all synthesis `chat()` calls (finish_research path, no-tool-calls path, max-turns path) from `tools=None, tool_choice="auto"` to `tools=TOOL_DEFINITIONS, tool_choice="none"`. Anthropic sees the tool definitions it requires (satisfying the message history constraint) but `tool_choice="none"` prevents any tool from being called, forcing a text response.
- Updated `BaseLLM.stream_chat` and `LiteLLMClient.stream_chat` to accept `tools` and `tool_choice` parameters. `_sse_stream_final_answer` now passes `tools=TOOL_DEFINITIONS, tool_choice="none"` to `stream_chat` for the streaming synthesis path.
- Removed `list_documents` from `agent_system_prompt.txt` (it's not in `TOOL_DEFINITIONS`); updated efficiency rules accordingly.
- Rewrote `debug_agent.py` to auto-discover valid document IDs from ChromaDB, set stdout to UTF-8 on Windows, and add a synthesis health check that detects when the final answer is blank or contains tool-call preamble.

---

## BUG-014 — Agent returns empty answer when Haiku writes a direct response after tool calls
**Status:** Fixed
**Discovered:** Phase 4 — entity extraction testing; observed after `list_entities` call followed by no `finish_research`

**Symptom:** When the agent called `list_entities` (or any tool) and then on the next turn Haiku decided to write a text answer directly without calling more tools or `finish_research`, the final response shown to the user was blank ("No Response").

**Root cause:** The "no tool calls" path in both `query()` and `stream_query()` discarded Haiku's already-written text answer and instead forwarded to Sonnet with the incomplete message history. The message list at that point ended with a `tool` role entry (the tool result). Sonnet's agent system prompt instructs it to call `finish_research` before writing a final answer; with `tool_choice="none"` preventing any tool calls, Sonnet had no valid action and returned 8 output tokens of blocked-tool-call artifacts — yielding 0 chars of text.

**Fix (`app/query/agent_service.py`):**
- In both `query()` and `stream_query()`, changed the "no tool calls" path to use Haiku's answer (`result.content`) directly rather than re-sending to Sonnet.
- `stream_query` now calls `_sse_final_answer(result.content or "")` (the same fallback path used when the model skips tools entirely).
- `query()` now constructs `AgentResponse` with `result.content` directly, using `model_tier="light"` since Haiku wrote the answer.
- The "upgrade to Sonnet" intent only works correctly via the `finish_research` path (which explicitly injects "Research complete. Compose your final cited answer now." as a directive). When Haiku returns a direct answer, using it as-is is correct and cheaper.

---

## BUG-001 — App logger output not visible in terminal
**Status:** Fixed
**Discovered:** Phase 3 frontend development

**Symptom:** `logger.info()` calls in `app.*` modules produced no output. Only PyMuPDF's raw C-library warnings (FontBBox lines) appeared.

**Root cause:** uvicorn configures only its own loggers (`uvicorn.*`). The Python root logger defaults to WARNING level with no handlers, so all `logger.info()` calls in `app.*` were silently dropped.

**Fix:** Added an explicit StreamHandler on the `app` namespace logger in `app/main.py`, with `propagate = False` to prevent double-logging. Also silenced noisy third-party loggers (`chromadb`, `httpx`, `sentence_transformers`).

---

## BUG-002 — Silent gaps during PDF parsing of large documents
**Status:** Fixed
**Discovered:** Ingesting the New Mexico SIP (318 MB, ~3,000 pages)

**Symptom:** After the initial "Parsing PDF" log line, the terminal went silent for several minutes. No indication whether the process was running or stuck.

**Root cause:** Three silent gaps:
1. `fitz.open()` on a 318 MB file takes 1–2 minutes with no log output
2. `pdfplumber.open()` on the same file (opened separately after fitz) also runs silent
3. The 100-page log interval meant up to ~4 minutes of silence between log lines on a 3,000-page document

**Fix (`app/ingestion/pdf_parser.py`):**
- Log file size before opening: `"Parsing PDF: nm_sip.pdf (318.4 MB)"`
- Log `"Opening PDF with PyMuPDF…"` before `fitz.open()` and `"PDF opened: 3024 pages"` after
- Log `"Opening PDF with pdfplumber…"` and `"pdfplumber ready"` around `pdfplumber.open()`
- Reduced log interval from every 100 pages to every 25 pages for large documents (>200 pages)

---

## BUG-003 — Ingestion blocks concurrent queries
**Status:** Fixed
**Discovered:** Phase 3, user submitted a query while NM SIP was ingesting

**Symptom:** Queries hung indefinitely while the embedding model was processing ingestion batches.

**Root cause:** PyTorch CUDA is not thread-safe. `embed_chunks()` (ingestion thread) and `embed_query()` (query request thread) both called `self._model.encode()` on the same GPU model concurrently, causing silent deadlocks or data corruption.

**Fix (`app/ingestion/embedder.py`):**
- Added `threading.Lock` on `LocalEmbedder`
- Changed `embed_chunks()` from a single large `encode()` call to a manual batch loop, acquiring and releasing the lock per batch. This means queries wait at most one batch duration (~1–3s) rather than the entire ingestion.

---

## BUG-004 — Kill safety: corrupt BM25 / document registry on server shutdown
**Status:** Fixed
**Discovered:** Phase 3, user killed server mid-ingestion on large document

**Symptom (potential):** If the server was killed while writing the BM25 pickle or document registry JSON, the file could be left in a partially-written corrupt state, causing failures on next startup.

**Root cause:** Both writes used direct file writes with no atomicity guarantee. A kill mid-write leaves a truncated file.

**Fix:**
- `app/db/bm25_index.py`: Write to `.pkl.tmp`, then `os.replace()` to atomically swap
- `app/db/vector_store.py`: Same pattern for `document_registry.json` → `.json.tmp` → `os.replace()`

`os.replace()` is atomic on both POSIX and Windows — the original file is untouched if the process is killed mid-write.

---

## BUG-005 — No ingestion progress feedback in UI
**Status:** Fixed
**Discovered:** Phase 3, NM SIP ingestion taking 1+ hour with no UI feedback

**Symptom:** The UI showed a static spinner for the entire ingestion duration. No way to tell which stage was running, how far along it was, or whether it was stuck.

**Fix:**
- **Backend:** Changed `POST /api/documents/upload` to return immediately (202) with a `job_id`. Ingestion runs in a background `asyncio` task that updates a job dict in `app.state.ingestion_jobs` at each stage. Added `GET /api/documents/jobs/{job_id}` polling endpoint.
- **Progress callbacks:** Wired `on_page_progress` through `PDFParser.parse()` and `on_batch_progress` through `LocalEmbedder.embed_chunks()`, feeding into the job dict via `IngestionService.ingest_document()`.
- **Frontend:** `useDocuments` hook polls the job endpoint every 2s after upload. `DocumentUpload` component renders a colour-coded progress panel with stage label, progress bar (exact % when page/batch counts are known), elapsed time, and estimated time remaining.

---

## BUG-006 — Embedding stalls on large table chunks (extreme padding overhead)
**Status:** Fixed
**Discovered:** NM SIP ingestion — batch 229/256 took 5+ minutes; prior batches ~1 second each

**Symptom:** Embedding throughput dropped from ~1 batch/second to 1 batch per several minutes starting around batch 229. VRAM was 21.8 GB free / 25.8 GB total — not an OOM issue.

**Root cause:** SentenceTransformer pads every text in a batch to the length of the longest sequence. The NM SIP contains very large table chunks (large appendix tables kept as single units by the chunker). When one of these lands in a batch of 32 chunks, all 32 are padded to e.g. 6,000+ tokens, making the batch 10–12× slower than a normal 500-token batch.

**Fix (`app/ingestion/embedder.py` + `app/config.py`):**
- Added `EMBEDDING_MAX_SEQ_LENGTH` config setting (default 4096 tokens)
- Applied as `self._model.max_seq_length = settings.embedding_max_seq_length` after model load — SentenceTransformer silently truncates inputs beyond this length
- Added per-batch character-count logging (`avg N chars, max N chars`) with a `*** LONG BATCH` warning flag when `max > 8000 chars`, making it easy to identify offending chunks in future runs
- Added CUDA VRAM logging at the start of embedding to distinguish memory pressure from content-length issues

**Trade-off:** Chunks longer than ~3,000 words have their tail truncated. For regulatory tables this is acceptable — the key data (column headers, first rows) is preserved. Raise `EMBEDDING_MAX_SEQ_LENGTH` in `.env` if truncation hurts retrieval quality on specific documents.

---

## BUG-007 — Streaming LLM errors crash the ASGI app with an unhandled ExceptionGroup
**Status:** Fixed
**Discovered:** Phase 3 — Anthropic API returned `AnthropicError - Overloaded` during a streaming query

**Symptom:** A transient Anthropic API overload caused a full server-side traceback (`ExceptionGroup: unhandled errors in a TaskGroup`). The frontend was left in an infinite streaming state (spinner never stopped); the error was invisible to the user.

**Root cause:** `QueryService.stream_query()` is a sync generator wrapped by Starlette's `iterate_in_threadpool`. When `LiteLLMClient.stream_query()` raised `InternalServerError` mid-iteration, the exception propagated up through Starlette's task group machinery rather than being caught and converted to a graceful response. The non-streaming path had a proper try/except; the streaming path did not.

**Fix (`app/query/query_service.py`, `frontend/src/`):**
- Wrapped the token iteration loop in `stream_query()` with `try/except Exception`. On error, yields `data: {"type": "error", "message": "..."}` SSE event and returns early.
- Added `SseErrorEvent` type to `frontend/src/types/api.ts`.
- Wired `error` event to the existing `onError` callback in `frontend/src/api/streaming.ts` — the frontend already handles `onError` by marking the message as failed and stopping the spinner.

---

## BUG-008 — App startup fails due to torch CVE-2025-32434 safety check
**Status:** Fixed
**Discovered:** Phase 3 — running `uv run uvicorn app.main:app --reload --port 8000`

**Symptom:** Application startup crashed with `ValueError: Due to a serious vulnerability issue in torch.load, even with weights_only=True, we now require users to upgrade torch to at least v2.6`.

**Root cause:** `pyproject.toml` capped torch at `<2.5.0` to preserve Intel Mac (x86_64) compatibility, leaving torch at 2.4.1. Newer versions of `transformers`/`sentence-transformers` added a runtime safety check that raises on torch < 2.6 due to CVE-2025-32434.

**Fix (`pyproject.toml`):** Changed torch constraint from `>=2.0.0,<2.5.0` to `>=2.6.0`. The Intel Mac cap was irrelevant on this Apple Silicon (aarch64) machine; torch 2.5+ never dropped aarch64 support. Upgraded to torch 2.10.0 via `uv sync`.

---

## BUG-010 — Bundle assignment silently fails to update UI
**Status:** Fixed
**Discovered:** Phase 3 — manual testing of BundleManager modal

**Symptom:** Clicking "Assign to Bundle" appeared to do nothing — the document remained in the unassigned dropdown and the bundle count did not change. After a full browser refresh the assignment was visible, confirming the backend had updated correctly.

**Root cause:** `useDocuments.assignToBundle` called `assignDocumentToBundle` (PUT), then immediately called `listDocuments()` and `listBundles()` to refresh state. If either refetch threw (e.g. a transient network error), the error propagated up through `onAssignToBundle` → `handleAssign` → `void handleAssign()` where `void` silently discarded it. The state was never updated even though the PUT had already succeeded.

**Fix (`frontend/src/hooks/useDocuments.ts`):** Apply the `DocumentRecord` returned by the PUT immediately via `setDocuments(prev => prev.map(...))` so the UI always reflects the change. The subsequent refetch is wrapped in a try-catch and treated as best-effort. Same pattern applied to `removeFromBundle`.

**Fix (`frontend/src/components/documents/BundleManager.tsx`):** Added error state to `handleAssign`; errors are now caught and displayed below the Assign button instead of being swallowed by `void`.

---

## BUG-011 — `[Excerpt N, Pages X-Y]` citations rendered as raw text instead of clickable badges
**Status:** Fixed
**Discovered:** Phase 3 — manual testing of query responses

**Symptom:** Many citation markers in LLM answers appeared as plain text (e.g. `[Excerpt 3, Pages 76-77]`) instead of being converted to clickable inline badges that open the PDF viewer.

**Root cause:** Two conflicting citation rules in `data/prompts/system_prompt.txt` — Rule 4 said use `[Page X] "quoted text"` for all citations, while Rule 7 said use `[Excerpt N]`. Claude combined them into hybrid citations like `[Excerpt 3, Pages 76-77]`. The frontend regex `/\[Excerpt\s+(\d+)\]/` required `]` immediately after the digits, so it failed to match the extended format.

**Fix (`data/prompts/system_prompt.txt`):** Removed all citation formats except `[Excerpt N]`. Rule 5 now explicitly states: write `[Excerpt N]` only — no `[Page X]`, no `[Excerpt N, Pages X-Y]`, no other variations. The `[Page X] "quoted text"` format was initially preserved for verbatim quotes but removed in a follow-up fix when it too appeared as raw text (a bare page number without document context is not navigable anyway — the page info is already embedded in the excerpt badge label).

**Fix (`frontend/src/components/conversation/MessageBubble.tsx`):** Updated regex from `/\[Excerpt\s+(\d+)\]/gi` to `/\[Excerpt\s+(\d+)[^\]]*\]/gi` so any variation Claude produces is still converted to a clickable badge.

---

## BUG-012 — Figure extraction prompt caching silently disabled for all calls
**Status:** Fixed
**Discovered:** Phase 4 — analysis of `data/logs/usage.jsonl` after Hawaii SIP ingestion

**Symptom:** All 48 figure extraction calls across two ingestion runs showed
`cache_read_tokens=0` and `cache_write_tokens=0`. Table extraction on the same model
with structurally identical code correctly cached its prompt (`cache_write_tokens=4,463`
on the first two concurrent calls, `cache_read_tokens=4,463` on all subsequent). Figure
extraction paid full input token rate on every page, wasting ~90% of the per-call cost
that caching would have eliminated.

**Root cause:** LiteLLM's `AnthropicConfig.translate_system_message()` extracts the
system message from the messages list and places it into the top-level `system` parameter
in the request body. For vision API calls (where the user message contains a base64
image), this translation silently drops the `cache_control` block from the system content
before sending to Anthropic — so Anthropic never receives a cache instruction and treats
every call as a fresh (uncached) input. Why table extraction was unaffected despite using
the identical `_build_vision_messages()` helper is unclear; no code-level difference was
found that explains the asymmetry, and the root cause was not definitively identified
through static analysis alone.

**Fix (`app/ingestion/figure_extractor.py`, `tests/test_figure_extractor.py`):**
- Replaced `_build_vision_messages()` (which embedded the system as a messages-list
  entry) with `_build_vision_call_args()`, which returns a `(messages, extra_body)` tuple.
- For Anthropic models: `extra_body = {"system": [{"type": "text", "text": ...,
  "cache_control": _CACHE_CONTROL_5M}]}` is passed directly to `litellm.completion()`.
  LiteLLM merges `extra_body` into the final HTTP request body **after** all message
  translation has occurred, so `cache_control` reaches Anthropic intact. The `messages`
  list contains only the user message with the image.
- For non-Anthropic models: system is still a plain string in the messages list;
  `extra_body` is `None`. No behaviour change for non-Anthropic providers.
- Both `_extract_page_figures` and `_extract_page_tables` updated to use the new helper.
- `TestVisionMessageStructure` in `tests/test_figure_extractor.py` replaced by
  `TestVisionCallArgs` asserting on the `(messages, extra_body)` return signature.

---

## BUG-009 — Test mock `fake_embed` rejects `on_batch_progress` keyword argument
**Status:** Fixed
**Discovered:** Phase 4 figure extraction implementation — unit tests failed when adding `FigureExtractor` integration.

**Symptom:** `TestIngestionService` unit tests raised `TypeError: fake_embed() got an unexpected keyword argument 'on_batch_progress'` even though the production code was correct.

**Root cause:** The `mock_embedder` fixture defined `fake_embed(chunks)` with only a positional argument. `IngestionService.ingest_document()` calls `embed_chunks(all_chunks, on_batch_progress=<lambda>)` with a keyword argument for progress reporting. The mock's `side_effect` function did not accept `**kwargs`, so it raised on the first call.

**Fix (`tests/test_ingestion_service.py`):** Changed `fake_embed(chunks)` to `fake_embed(chunks, **kwargs)` so the mock accepts and ignores the progress callback, matching the real embedder's signature.

---

## BUG-010 — Max-turns forced synthesis produces planning text instead of a final answer
**Status:** Fixed
**Discovered:** User testing — agent reached max_turns and returned "Status/Next step" planning text.

**Symptom:** When the agent exhausted `AGENT_MAX_TURNS` without calling `finish_research`, the forced synthesis call returned the agent's internal planning monologue ("Status: I now have substantial evidence... Next step: Search for...") instead of a proper cited answer.

**Root cause:** The normal `finish_research` path appends a `tool` result message `"Research complete. Compose your final cited answer now."` before the synthesis call, which signals Claude to switch from planning mode to answer mode. The max-turns fallback path (`query()` and `stream_query()`) called `chat()` / `stream_chat()` with `tool_choice="none"` but no equivalent instruction, so Claude continued generating planning-style text.

**Fix (`app/query/agent_service.py`):** Added a `user` message before the forced synthesis call in both `query()` and `stream_query()`: `"You have reached the maximum number of research steps. Based on all the evidence gathered so far, write your complete final answer now. Include specific citations with page numbers. Do not continue planning."`

---

## BUG-011 — Agent has no context for follow-up queries after max_turns
**Status:** Fixed
**Discovered:** User testing — after max_turns warning, user prompted agent to continue but it had no memory of the prior conversation.

**Symptom:** Each new query starts fresh. When a user sent a follow-up ("please continue"), the agent had no knowledge of what was previously researched or answered.

**Root cause:** `agent_service.py` builds the `messages` array from scratch on every call — only `[system_prompt, current_user_query]`. No conversation history is passed by the frontend or accepted by the backend.

**Fix:**
- `app/models/schemas.py`: Added `conversation_history: list[dict] | None = None` to `AgentRequest`.
- `app/query/agent_service.py`: Both `query()` and `stream_query()` now inject `request.conversation_history` into `messages` between the system prompt and the current user query (if provided).
- `frontend/src/types/api.ts`: Added `conversation_history` field to `AgentRequest` interface.
- `frontend/src/hooks/useConversation.ts`: Added `messagesRef` (mirrors `isQueryingRef` pattern) to read current messages without a stale closure. Before each agent query, builds conversation history from the last 6 completed messages (3 Q&A pairs) and passes it to `streamAgentQuery`.


---

## BUG-013 — FTS migration caused production outage: GENERATED ALWAYS AS STORED rewrites entire table
**Status:** Fixed
**Discovered:** Production deployment of `feat/ingestion-ui-overhaul` PR (March 2026).

**Symptom:** After merging to main and deploying, the ingestion UI showed no documents and the API returned `UndefinedColumn: column "has_toc" does not exist` on every `/api/documents` and `/api/bundles` request. All subsequent queries in the same connection failed with `InFailedSqlTransaction`.

**Root cause:** The FTS migration (`d1e2f3a4b5c6`) used `ALTER TABLE chunks ADD COLUMN fts_vector tsvector GENERATED ALWAYS AS (to_tsvector('english', text)) STORED`. PostgreSQL executes this as a full table rewrite — it computes and stores the tsvector for every existing row in a single blocking transaction, holding an exclusive lock for the duration. On a large corpus this takes 10+ minutes. The ECS health check timeout fired before the migration completed, ECS killed the task, and PostgreSQL rolled back the transaction. The service cycled repeatedly without ever finishing the migration, so the DB remained at the pre-FTS revision (`c4a1b2d3e5f6`). The newly deployed application code expected the quality signals columns (`has_toc` etc.) added by the next migration in the chain — but that migration could never run because the FTS migration never committed.

**Fix (`alembic/versions/20260310_d1e2f3a4b5c6_add_fts_to_chunks.py`):** Replaced `GENERATED ALWAYS AS STORED` with:
1. Plain nullable `ALTER TABLE chunks ADD COLUMN fts_vector tsvector` — O(1), no table rewrite, no lock.
2. A `BEFORE INSERT OR UPDATE` trigger (`chunks_fts_trigger`) that populates `fts_vector` on every write — same ongoing-sync guarantee as GENERATED, zero startup cost.
3. GIN index created on the (initially null) column — instantaneous.

Existing chunks have `fts_vector = NULL` until re-ingested or until the backfill SQL is run manually (documented in the migration docstring). They remain searchable via vector similarity in the interim.

**Lesson:** Never use DDL that rewrites every row (GENERATED ALWAYS AS STORED, NOT NULL without a default, column type changes) in an Alembic migration against a large production table. Always add nullable columns first, then populate with a trigger or a separate out-of-transaction backfill script.
