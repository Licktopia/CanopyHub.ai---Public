# Plan: Multiple Conversation Threads

## Current State

Conversations are fully ephemeral. A single conversation lives in React state backed by `sessionStorage` — it's tied to a browser tab and evaporates when the tab closes. There is no database backing, no conversation history in the sidebar, and no ability to switch between threads. The `NewConversationButton` component exists but is currently unused.

The query service receives `conversation_history` as a list of prior `{ role, content }` pairs sent by the frontend on each request — the backend never stores them.

---

## Goals

1. Users can maintain multiple named conversation threads and switch between them
2. Conversations persist across sessions (stored in the database)
3. Users can delete conversations
4. "Clear chat" is replaced by a flow that keeps the existing conversation in history
5. Conversations have a title (Haiku-generated after first turn, user-editable)
6. A limit of 25 conversations per user, with a guided flow when the limit is reached
7. Users can export a conversation as a PDF or Word document (user chooses format)
8. Users can generate an AI summary for any conversation on demand
9. Each message shows a timestamp: relative ("2 hours ago") for today, absolute ("Mar 15, 2:34 PM") for older

---

## Database Schema

Two new tables. Messages are stored one row per Q&A turn (query + answer together), which is the natural unit for both display and export.

```sql
-- Conversation container
CREATE TABLE conversations (
    conversation_id      UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id              UUID        NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    account_id           UUID        NOT NULL REFERENCES accounts(account_id),
    title                TEXT        NOT NULL,  -- Haiku-generated after first turn; user-editable
    bundle_id            UUID        REFERENCES bundles(bundle_id) ON DELETE SET NULL,
    program              TEXT,                  -- ProgramType at time of creation (informational)
    summary              TEXT,                  -- AI-generated, nullable, on-demand
    summary_generated_at TIMESTAMPTZ,           -- to detect stale summaries
    message_count        INT         NOT NULL DEFAULT 0,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_message_at      TIMESTAMPTZ
);

CREATE INDEX ON conversations (user_id, last_message_at DESC);
CREATE INDEX ON conversations (account_id);

-- One row per completed Q&A turn
CREATE TABLE conversation_messages (
    message_id       UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    conversation_id  UUID        NOT NULL REFERENCES conversations(conversation_id) ON DELETE CASCADE,
    turn_index       INT         NOT NULL,   -- 0-based, for ordering
    query            TEXT        NOT NULL,   -- user's question
    answer           TEXT,                   -- assistant's answer (null while pending)
    sources          JSONB,                  -- cited SourceChunks (serialized)
    tool_steps       JSONB,                  -- agent tool call log
    usage            JSONB,                  -- token counts + cost (UsageInfo)
    quality_tier     TEXT,
    model            TEXT,
    is_agent_mode    BOOLEAN     NOT NULL DEFAULT true,
    warning          TEXT,                   -- e.g. max-turns exceeded
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (conversation_id, turn_index)
);

CREATE INDEX ON conversation_messages (conversation_id, turn_index);
```

**Migration notes:**
- Both tables use `ADD COLUMN`-free DDL — just `CREATE TABLE`. Safe for rolling deploys.
- `bundle_id ON DELETE SET NULL` — deleting a bundle orphans the conversation but doesn't delete it. The conversation's title and messages remain readable even without a live bundle.
- `document_ids` removed — scope is locked to bundle only (see Scope section below).
- `summary_generated_at` tracks when the summary was last generated, so we can show a "stale" indicator when new messages have been added since.

---

## API Design

All endpoints live on the **query service** (`port 8000`), under `/api/conversations`. Auth is required on all.

```
POST   /api/conversations                                          Create a new conversation
GET    /api/conversations                                          List user's conversations (sorted by last_message_at DESC)
GET    /api/conversations/{conversation_id}                        Get conversation + all messages
PATCH  /api/conversations/{conversation_id}                        Update title
DELETE /api/conversations/{conversation_id}                        Delete conversation + all messages

POST   /api/conversations/{conversation_id}/messages               Append a completed turn
POST   /api/conversations/{conversation_id}/title                  Generate Haiku title (called after first turn)
POST   /api/conversations/{conversation_id}/summary                Generate AI summary (Haiku)
GET    /api/conversations/{conversation_id}/export                 Export (?format=pdf|docx|json)
```

**Create conversation** (`POST /api/conversations`):
```json
{
  "bundle_id": "uuid",
  "program": "regional_haze"
}
```
- No title required at creation — a placeholder title is set from the first query (first 60 chars), then replaced by the Haiku-generated title after the first turn completes
- Returns the new `conversation_id`

**List conversations** (`GET /api/conversations`):
```json
{
  "conversations": [
    {
      "conversation_id": "uuid",
      "title": "BART Analysis — Sherburne Edwards Facility",
      "message_count": 7,
      "last_message_at": "2026-03-15T14:22:00Z",
      "bundle_id": "uuid",
      "bundle_title": "Montana RH SIP 2024",
      "summary": "Analysis of BART requirements for the Sherburne Edwards facility..."
    }
  ],
  "total": 12,
  "limit": 25
}
```

`GET /api/conversations` always includes `"limit": 25` in the response so the frontend knows when to show the limit-reached flow.

---

## Conversation Limit

**Hard limit: 25 conversations per user** (not per account — each lawyer manages their own threads independently).

**When the limit is reached:**

Clicking "New conversation" opens a modal rather than being disabled outright:

> *"You've reached your 25-conversation limit."*
>
> *To create a new conversation, delete or export one of your existing ones.*
>
> [ list of conversations, oldest first, each with Export / Delete actions ]
>
> [ Cancel ]

This gives the user control over which conversation to remove and surfaces the export action right in the moment rather than making them hunt for it. Once they free up a slot, the modal closes and the new conversation is created automatically.

---

## Conversation Title

**Placeholder (immediate):** When the conversation is created in the DB (on first message send), the title is set to the first 60 chars of the first query, trimmed to the nearest word. This appears in the sidebar immediately so the list is never blank.

**Haiku title (after first turn):** Once the first turn completes (streaming done, citations parsed), a background call to `POST /api/conversations/{id}/title` asks Haiku to generate a 6–8 word descriptive title (e.g. *"BART Analysis — Sherburne Edwards Facility"*). The sidebar title updates silently — no loading state needed, the placeholder is readable in the meantime.

**User-editable:** The title is editable inline from both the conversation list item and the conversation header. `PATCH /api/conversations/{id}` with `{ "title": "..." }`.

---

## Document Scope

Conversations are **locked to a bundle**. The bundle is chosen before the first message (via the existing document scope selector) and cannot be changed after the first message is sent.

Rationale: the LLM's conversation history accumulates references to specific documents within that bundle. Changing bundle mid-conversation would make follow-up questions incoherent.

The scope selector shifts to a read-only label after the first message. To research a different bundle, the user starts a new conversation.

Individual documents within the bundle do not need to be locked — the user can adjust which documents are in scope between turns if needed, since the bundle provides the stable context anchor.

---

## "Clear Chat" → "New Conversation"

The current "Clear chat" button in the `ConversationThread` toolbar changes behavior:

- **If the current conversation has messages:** Button is relabeled **"New conversation"**. Clicking it creates a new empty conversation and switches to it. The old conversation remains in history — no deletion, no confirmation needed.

- **If the current conversation has no messages yet** (blank state): Button is hidden or grayed out — there's nothing to clear and nowhere to go.

- **Confirmation guard:** Only show a confirmation dialog if streaming is currently in progress. Never prompt on an idle conversation.

**Conversation creation timing:** The conversation record is created in the DB when the user sends their **first message**, not when they click "New conversation". Before the first message it's just local state, which avoids empty records in the database.

---

## Layout

### Desktop

The current sidebar has three sections: app header (logo + tutorial), DocumentLibrary, and user footer.

**Proposed change: tabbed sidebar.**

```
[ Conversations ]  [ Documents ]
```

- **Conversations tab** (default): conversation list + "New conversation" button at top
- **Documents tab**: current DocumentLibrary, unchanged

**Conversation list item:**
```
┌──────────────────────────────────────┐
│ BART Analysis — Sherburne Edwards    │  ← Haiku-generated title (truncated)
│ Montana RH SIP 2024 · 7 turns        │  ← bundle title + turn count
│ Mar 15                               │  ← last_message_at
│                                [···] │  ← action menu
└──────────────────────────────────────┘
```

Active conversation is highlighted. Clicking switches to it. List is sorted most-recent-first.

**Action menu (···) per conversation:**
- Rename
- Generate summary / View summary (label toggles based on whether summary exists)
- Export → PDF / Word / JSON
- Delete
- Export & Delete (single action — exports then immediately deletes; shown when at the limit)

**Conversation header** (above the message thread):
- Conversation title (click to rename inline)
- Bundle name — read-only once conversation has messages
- AI-generated summary if one exists (collapsed by default, expandable)
- "Outdated — regenerate?" indicator when `last_message_at > summary_generated_at`

### Mobile

Same tab structure inside the slide-out drawer:

```
[ Conversations ]  [ Documents ]
```

- Conversations tab is the default when the drawer opens
- List items are tap-friendly (min 44px height)
- Tapping a conversation closes the drawer and loads it
- Action menu (···) opens as a bottom sheet
- "New conversation" is a full-width tappable row at the top: `[ + New conversation ]`

---

## Message Timestamps

Each message (both user and assistant) shows a small timestamp below the bubble.

**Format:**
- **Today:** relative time — "just now", "5 minutes ago", "2 hours ago"
- **Yesterday and older:** absolute — "Mar 15, 2:34 PM" (user's local timezone)

Formatted in the browser using `Intl.RelativeTimeFormat` (today) and `Intl.DateTimeFormat` (older). No server-side timezone handling needed — `created_at` is stored as UTC, formatted client-side.

---

## Export

### What gets exported

**Cover section:**
- Conversation title
- Date range (first turn → last turn)
- Bundle name and program
- AI-generated summary as "Executive Summary" (if one exists)

**For each Q&A turn:**
1. User's question
2. Assistant's answer, with `[Excerpt N]` replaced by inline `(N)` references
3. **Sources for this answer** — listed directly after the answer (inline, not appendix):
   ```
   (1) Montana RH SIP 2024, p. 47
       "The baseline period visibility impairment for Sherburne Edwards is 2.3 dv..."
   (2) EPA Proposal, p. 12
       "The state's use of Q/d for apportionment is consistent with EPA guidance..."
   ```
4. Tool steps are **not** exported

**Appendix — All Sources:** At the end of the document, a deduplicated list of every unique excerpt cited across the whole conversation, grouped by document. Useful for pulling all references to a specific document.

So: sources appear **both inline** (after each answer) **and in the appendix** (at the end). The lawyer gets immediate context when reading and a consolidated reference list at the back.

### PDF and Word

Both are server-side. User picks the format from the export dialog (`?format=pdf|docx`).

**PDF:** Jinja2 HTML template → `weasyprint` → PDF download.

**Word (DOCX):** `python-docx` with a lightweight markdown-to-docx pass:
- `**bold**` → Bold run
- `- bullets` → List paragraph style
- `### headers` → Heading 3 style
- Heading 1: conversation title
- Heading 2: each user question
- "Executive Summary" block at top if summary exists

### Export with optional summary

The export dialog includes a checkbox:

> ☐ Include AI summary
> *(generates now if not already available)*

- If checked and summary exists: included at no cost
- If checked and no summary: Haiku generates it first, then the download starts
- If unchecked: export proceeds immediately, summary omitted

### JSON export and local save

`GET /api/conversations/{id}/export?format=json` — full conversation as a JSON file (metadata + all messages + sources). Machine-readable backup for device storage.

**"Save to device"** is a one-click shortcut available in the `[···]` action menu and in the limit-reached modal — downloads the JSON instantly without opening the export dialog. No format picker, no summary checkbox. Fastest path for a lawyer archiving a conversation to free up a slot.

The distinction in the UI:
- **Save to device** — one click, instant JSON download
- **Export** — opens format picker (PDF / Word / JSON) with optional summary checkbox

### JSON import

Users can restore a previously saved JSON file back into the app. This completes the local backup loop — save to device to free a slot, restore later when needed.

**Backend:** `POST /api/conversations/import` accepts a JSON body matching the `ConversationDetail` schema. The service:
1. Creates a new conversation (enforces the 25-limit — import counts the same as create)
2. Inserts all messages in bulk via a single multi-row INSERT
3. Restores `title`, `bundle_id`, `program`, `summary`, `summary_generated_at` from the file
4. Returns the new `conversation_id` (fresh UUID — not the original, IDs must be unique per DB)

**Frontend:** "Import conversation" link at the bottom of the sidebar Chats tab, opens a native file picker filtered to `.json`. On selection, reads the file, POSTs to `/api/conversations/import`, refreshes the conversation list, and switches to the restored conversation.

**Validation:** The import endpoint validates the JSON against the expected schema (Pydantic parsing) and returns a clear error if malformed or from an incompatible version.

**What carries over:** title, messages (query + answer + sources), bundle_id, program, summary. Tool steps are preserved in the JSON but not re-imported. If the referenced bundle no longer exists, `bundle_id` is set to NULL — conversation is still fully readable.

---

## AI Summary

**On-demand.** User triggers via action menu → "Generate summary".

**Implementation:**
- `POST /api/conversations/{id}/summary`
- Haiku call with all Q&A turns (query + answer text only, no tool steps)
- Prompt in `query/runtime_prompts/conversation_summary.txt`: 3–5 sentences covering what was researched, what was found, and key citations
- Result stored in `conversations.summary`, timestamp in `conversations.summary_generated_at`
- Returns `{ "summary": "..." }` — frontend updates local state

**Cost:** ~$0.003–0.005 per summary (10-turn conversation at Haiku rates). Negligible.

**Stale indicator:** When `last_message_at > summary_generated_at`, show a subtle "Outdated — regenerate?" prompt in the conversation header.

**Display locations:**
- Conversation list: summary as subtitle (truncated ~120 chars) if it exists
- Conversation header: full text in collapsible section
- Exports: "Executive Summary" at top (if included)

---

## Device Backup / JSON Download and Import

**Saving:** "Save to device" in the `[···]` action menu downloads the full conversation as JSON instantly. In the limit-reached modal, "Save & Delete" saves to JSON then immediately deletes the conversation, freeing the slot in one action.

**Restoring:** "Import conversation" at the bottom of the sidebar Chats tab lets the user load a previously saved JSON file back into the app. The restored conversation counts against the 25-limit like any other.

---

## State Management (Frontend)

**New hooks:**
- `useConversations` — loads the conversation list from API on mount, handles create/delete/switch
- `useConversation(conversationId)` — loads a specific conversation's messages from API, handles saving turns

**Active conversation:** `activeConversationId` stored in localStorage so the last-viewed conversation is restored on page load.

**Saving messages:**
1. User sends query → turn added to local state immediately (optimistic)
2. Streaming completes + citations parsed → `POST /api/conversations/{id}/messages` with the full turn
3. After first turn: background call to `POST /api/conversations/{id}/title` to generate Haiku title

**Switching conversations:** fetch from API, replace active message list. No cache for now — conversations are fetched fresh on each switch (they're not large enough to warrant caching).

---

## Privacy

Conversations are now stored in the database with full query text and answer text. Updates to `privacy-and-data-security.md`:

- Add `conversations` and `conversation_messages` to the "What We Store Per User" table with `ON DELETE CASCADE` deletion behavior
- Mark the `conversations` future item in the deletion flow table as implemented

**Log gap fix (same PR):** Add `user_id` to `usage.jsonl` and `retrieval_rank.jsonl` records. One-line change in `agent_service.py` where those log calls are made. Closes the GDPR erasure gap identified in the privacy doc.

---

## Flowcharts

### Starting a New Conversation

```mermaid
flowchart TD
    A["User clicks\n'New conversation'"] --> B{At 25-conversation\nlimit?}
    B -- No --> C[Create blank local state\nscope selector unlocked]
    B -- Yes --> D[Open limit-reached modal\nwith oldest conversations listed]
    D --> E{User action}
    E -- Export & Delete --> F[Export chosen conversation\nthen delete it]
    F --> C
    E -- Delete --> G[Delete chosen conversation]
    G --> C
    E -- Cancel --> H[Stay on current conversation]

    C --> I[User picks bundle\nand sends first message]
    I --> J[Create conversation in DB\nwith placeholder title = first 60 chars of query]
    J --> K[Lock bundle scope\nscope selector becomes read-only label]
    K --> L[Stream response]
    L --> M[Save completed turn\nto conversation_messages]
    M --> N[Call Haiku to generate title\nin background]
    N --> O[Update conversations.title\nSidebar updates silently]
```

### Switching Conversations

```mermaid
flowchart LR
    A[User clicks\nconversation in sidebar] --> B{Streaming\nin progress?}
    B -- Yes --> C[Show confirmation:\n'Stop current query and switch?']
    C -- Cancel --> D[Stay on current]
    C -- Confirm --> E[Cancel stream]
    E --> F[Fetch conversation + messages\nfrom API]
    B -- No --> F
    F --> G[Replace active message list\nRender conversation thread]
    G --> H[Update activeConversationId\nin localStorage]
```

### Saving a Message Turn

```mermaid
flowchart TD
    A[User sends query] --> B[Add pending turn\nto local state optimistically]
    B --> C[Stream SSE response\nfrom /api/agent]
    C --> D[Streaming complete\nParse citations]
    D --> E[POST /api/conversations/id/messages\nwith full completed turn]
    E --> F[Update message_count\nand last_message_at\non conversation]
    F --> G{First turn?}
    G -- Yes --> H[POST /api/conversations/id/title\nHaiku generates title in background]
    H --> I[PATCH conversations.title\nSidebar updates]
    G -- No --> J[Done]
    I --> J
```

### Conversation Deletion

```mermaid
flowchart TD
    A[User opens action menu ···] --> B[Click Delete]
    B --> C[Confirmation dialog:\n'Delete this conversation?\nThis cannot be undone.']
    C -- Cancel --> D[Dismiss]
    C -- Delete --> E[DELETE /api/conversations/id]
    E --> F[CASCADE deletes\nall conversation_messages]
    F --> G{Was this the\nactive conversation?}
    G -- Yes --> H[Switch to most recent\nremaining conversation]
    G -- No --> I[Remove from sidebar list]
    H --> I
```

### Export Flow

```mermaid
flowchart TD
    A[User clicks Export\nin action menu] --> B[Export dialog opens:\nFormat: PDF / Word / JSON\n☐ Include AI summary]
    B --> C{Summary\ncheckbox checked?}
    C -- Yes --> D{Summary\nalready exists?}
    D -- Yes --> E[Include existing summary]
    D -- No --> F[POST /api/conversations/id/summary\nGenerate via Haiku]
    F --> E
    C -- No --> G[No summary in export]
    E --> H[GET /api/conversations/id/export\n?format=pdf or docx or json]
    G --> H
    H --> I[Backend renders:\nCover + Q&A turns + inline sources\n+ All Sources appendix]
    I --> J[Download file]
```

### Save to Device and Import

```mermaid
flowchart TD
    subgraph Save["Save to Device"]
        A[User clicks 'Save to device'\nin action menu] --> B[GET /api/conversations/id/export?format=json]
        B --> C[Browser downloads JSON file]
    end

    subgraph LimitSave["Save & Delete at Limit"]
        D[User at limit clicks\n'Save & Delete' in modal] --> E[GET export?format=json]
        E --> F[Browser downloads JSON]
        F --> G[DELETE /api/conversations/id]
        G --> H[Slot freed\nNew conversation created]
    end

    subgraph Import["Import from Device"]
        I[User clicks 'Import conversation'\nin sidebar Chats tab] --> J[Native file picker\nfiltered to .json]
        J --> K[Read file contents]
        K --> L{Valid schema?}
        L -- No --> M[Show error:\n'Invalid conversation file']
        L -- Yes --> N[POST /api/conversations/import]
        N --> O{At 25-conversation limit?}
        O -- Yes --> P[Return 409\nShow limit-reached modal]
        O -- No --> Q[Create conversation\nBulk insert messages]
        Q --> R{bundle_id still exists?}
        R -- Yes --> S[Restore with original bundle]
        R -- No --> T[Set bundle_id to NULL\nConversation still readable]
        S --> U[Refresh list\nSwitch to restored conversation]
        T --> U
    end
```

### Summary Lifecycle

```mermaid
flowchart LR
    A[No summary] --> B[User clicks\n'Generate summary']
    B --> C[POST /api/conversations/id/summary]
    C --> D[Haiku call:\nall Q&A text as context]
    D --> E[Store in conversations.summary\nSet summary_generated_at]
    E --> F[Summary displayed\nin header + sidebar]
    F --> G{New messages\nadded later?}
    G -- Yes --> H['Outdated — regenerate?'\nindicator shown in header]
    H --> B
    G -- No --> F
```

---

## Implementation Phases

### Phase 1 — Backend Foundation
- [ ] Alembic migration: `conversations` + `conversation_messages` tables
- [ ] Pydantic schemas: `ConversationCreate`, `ConversationSummary`, `ConversationDetail`, `ConversationMessageCreate`, `ConversationMessageRow`
- [ ] `ConversationService` in `query/conversation_service.py`: CRUD, title generation, summary generation, export
- [ ] API router `query/api/conversations_api.py`: all endpoints
- [ ] Wire router into `query/main.py`
- [ ] Add `user_id` to usage and retrieval rank log records
- [ ] Update `privacy-and-data-security.md`
- [ ] Tests: `tests/query/test_conversations_api.py`

### Phase 2 — Frontend Core
- [ ] Tab switcher in `Sidebar.tsx` (Conversations / Documents)
- [ ] `ConversationList` component: list items, active highlight, action menu (desktop), bottom sheet (mobile)
- [ ] `useConversations` hook: load list, create, delete, switch, limit-reached modal
- [ ] Refactor `useConversation` to accept `conversationId`, load from API, save turns after completion, trigger Haiku title after first turn
- [ ] Rename "Clear chat" → "New conversation" with updated behavior
- [ ] Conversation header: title (inline rename), bundle name (read-only after first message), summary display + stale indicator
- [ ] Message timestamps: relative for today, absolute for older
- [ ] Mobile: tab switcher in drawer, bottom sheet action menu
- [ ] localStorage persistence of `activeConversationId`

### Phase 3 — Export & Import
- [ ] Backend export endpoint: Jinja2 template + weasyprint (PDF), python-docx (DOCX), JSON
- [ ] Markdown-to-docx pass for answer text
- [ ] `[Excerpt N]` → inline `(N)` citation rendering + sources block per answer + appendix
- [ ] Export dialog in frontend: format picker + optional summary checkbox
- [ ] "Save to device" one-click JSON download in action menu
- [ ] "Save & Delete" single action in limit-reached modal
- [ ] `POST /api/conversations/import` backend endpoint (bulk message insert, limit enforced)
- [ ] Import file picker in sidebar Chats tab ("Import conversation" link)

### Phase 4 — Summary
- [ ] `POST /api/conversations/{id}/summary` endpoint
- [ ] Haiku summary prompt (`query/runtime_prompts/conversation_summary.txt`)
- [ ] Stale summary indicator in conversation header
- [ ] Summary in export (when checkbox checked, generate if needed)
