nd# Scope Selection Improvements

**Branch:** `feat/scope-selection-improvements`

## Goal

Allow the user to select multiple documents within a bundle without scoping all documents in that bundle. This enables precise cross-document comparison queries ("compare X in the SIP to Y in the EPA proposal") while leveraging the existing agent tool architecture.

---

## New Scope Type

Add a `documents` variant to the `QueryScope` discriminated union:

| Scope type | Meaning |
|---|---|
| `bundle` | All documents in a bundle (existing) |
| `document` | Single document (existing) |
| `documents` | Explicit list of document IDs (new) |

**Frontend** (`types/api.ts`):
```ts
{ type: 'documents'; document_ids: string[] }
```

**Backend** (`shared/models/schemas.py`): add `document_ids: list[str] | None = None` to `AgentRequest` and `QueryRequest`.

---

## UI Interaction Model

Within each expanded bundle section in the sidebar, individual documents get **checkboxes**.

- **Checkbox click** → toggles the document in/out of a multi-doc selection → `{ type: 'documents', document_ids: [...] }`
- **Bundle header click** → `{ type: 'bundle' }` as before; clears any checkbox selection
- **Cross-bundle selection** → not allowed in v1; selecting a doc in a different bundle clears the previous selection
- **Ungrouped standalone docs** → keep existing click-to-select; no checkboxes

**Bundle header label** updates when a partial selection is active:
`"Hawaii SIP (2 / 5 selected)"`

**Scope badge in QueryBar** — new green color treatment for `documents` scope:
`"2 documents — Hawaii SIP"`

---

## Files to Change

| File | Change |
|---|---|
| `query/frontend/src/types/api.ts` | Add `documents` variant to `QueryScope`; add `document_ids` to `AgentRequest` |
| `query/frontend/src/components/documents/DocumentLibrary.tsx` | Add checkboxes to `BundleSection`, update selection logic and bundle header label |
| `query/frontend/src/components/documents/DocumentItem.tsx` | Accept `isChecked`/`onCheck` props |
| `query/frontend/src/components/query/QueryBar.tsx` | Handle `documents` scope in badge display and `handleSend` |
| `shared/models/schemas.py` | Add `document_ids` to `AgentRequest`/`QueryRequest` |
| `query/retriever.py` | Add `document_ids` param to `retrieve()` |
| `query/agent_service.py` | Pass `document_ids` through; build context for `documents` scope (see below) |
| `query/api/agent_api.py` | Accept `document_ids` from request body |

---

## Cross-Document Comparison: Making the Agent Work Well

The tool architecture already supports comparison queries. The agent can make separate targeted `retrieve` tool calls per document (tools accept `document_id` overrides at the tool level), then synthesize a comparison answer. No new tools or endpoints needed.

### Gap 1: Agent prompt guidance

The agent system prompt currently has no explicit guidance for multi-document retrieval. Without it, the agent may just retrieve from the full scope and hope all relevant content surfaces in the top results — unreliable for large bundles.

The trigger is not just explicit comparison language ("compare X to Y"). The lawyer will often ask questions that implicitly span multiple documents without using the word "compare" — e.g. "what did the state say about BART for Navajo, and how did EPA respond?" or "walk me through the state's analysis and EPA's final determination." These require the same targeted per-document retrieval pattern.

**Fix:** Add a section to the agent system prompt framed around multi-document queries, not comparisons:
> When a query involves information that likely exists in multiple specific documents (e.g. a state's position in a SIP, comments from a stakeholder, EPA's response in an RTC, a final rule determination), make separate targeted `retrieve` calls for each relevant document rather than relying on a single broad retrieval. Use the document listing in your context to identify which document IDs to target.

### Gap 2: Context injection for `documents` scope

When `bundle` scope is active, `agent_service.py` injects structured context listing all documents in the bundle (filename, role, document_id) into the system prompt. The agent uses this to resolve natural-language references like "the EPA proposal" or "Appendix A" to actual document IDs.

The new `documents` scope must inject the same structured listing — only for the selected documents — so the agent can make targeted tool calls by ID.

**Fix:** In `agent_service.py`, add a context-building branch for `document_ids` scope that mirrors the existing bundle context builder.

### Gap 3: Meaningful document roles

The agent resolves "the SIP" or "the proposal" from the injected document listing. This only works reliably if documents have descriptive `role` values (e.g. `"main"`, `"EPA Proposal"`, `"Appendix A — Emissions Inventory"`). Generic roles like `"supporting"` make disambiguation harder.

**Not a code change** — just something to keep in mind when ingesting documents. Good role labels are important for comparison queries to work well.

---

---

## Document Mention System (`@` in the Query Textarea)

Allow the user to type `@` in the query textarea to bring up an autocomplete popover listing the documents currently in scope. Selecting a document inserts its human-readable name into the query text and tracks its `document_id` as an explicit hint sent to the backend.

### Why this matters

Even with good context injection, natural-language document references ("the proposal", "Appendix A") can be ambiguous. An explicit mention lets the lawyer pinpoint exactly which document they mean without relying on the agent to guess — especially useful for comparison queries.

### Trigger and insertion

- **Trigger:** `@` character in the textarea
- **What gets inserted:** the document's human-readable label, e.g. `@Appendix A — Emissions Inventory`
- **What gets tracked:** the corresponding `document_id` is added to a `mentioned_document_ids` list that is sent with the query request
- The query text stays readable; the backend gets unambiguous ID hints alongside it

### Popover behavior

- Opens immediately when `@` is typed
- Filters the document list as the user continues typing (matches against filename and role)
- Documents shown: only those within the current scope (bundle, multi-doc selection, or all if no scope)
- Keyboard navigation: arrow keys to move, Enter or click to select, Esc to dismiss
- Selecting a document replaces the `@{typed fragment}` in the textarea with the formatted mention

### Backend change

Add `mentioned_document_ids: list[str] | None = None` to `AgentRequest`. When present, the agent system prompt gets an explicit note:

> The user explicitly referenced the following documents in their query: [list of names with IDs]. Prioritize these documents when making targeted retrieve calls.

This short-circuits document resolution ambiguity regardless of how the user phrased their query.

### Files to change (additions to the table above)

| File | Change |
|---|---|
| `query/frontend/src/components/query/QueryBar.tsx` | Add `@` mention detection, popover rendering, mention tracking state |
| `query/frontend/src/components/query/DocumentMentionPopover.tsx` | New component — the filtered document list popover |
| `shared/models/schemas.py` | Add `mentioned_document_ids` to `AgentRequest` |
| `query/agent_service.py` | Inject mentioned document hint into system prompt when `mentioned_document_ids` is present |
| `query/api/agent_api.py` | Accept `mentioned_document_ids` from request body |

### Design note: `@` vs `/`

`/` is the conventional trigger for commands (slash commands). `@` is the universal convention for mentioning a specific entity. Using `@` for document mentions keeps these semantics clean and leaves `/` available if we ever want slash commands in the textarea.

---

## Minor UI Polish

### 1. "Search Scope" label

The `Search Scope` label at the top of the sidebar (`DocumentLibrary.tsx`) should be centered and larger. Currently it is left-aligned with `text-xs`.

**Fix:** change to `text-sm` (or `text-base`), `font-semibold`, `text-center` and `w-full`.

### 2. Bundle checkbox to signal selectability

It is not obvious that clicking a bundle header selects all its documents. A checkbox next to the bundle name makes the affordance explicit and visually consistent with the per-document checkboxes being added.

**Behavior:**
- Checkbox is **checked** when the bundle is the active scope (`{ type: 'bundle' }`)
- Checkbox is **indeterminate** when some (but not all) documents in the bundle are individually selected via the new `documents` scope
- Checkbox is **unchecked** otherwise
- Clicking the checkbox toggles between bundle-scope-selected and deselected (same as clicking the bundle title already does)

**File:** `DocumentLibrary.tsx` — `BundleSection` component.

---

## What Does Not Need to Change

- The `HybridRetriever` already converts bundle scope to a list of doc IDs internally — adding a direct `document_ids` path is a small, natural extension of existing logic.
- No new agent tools needed. Two sequential `retrieve` calls is the correct pattern for comparison.
- No changes to the conversation history or streaming infrastructure.
