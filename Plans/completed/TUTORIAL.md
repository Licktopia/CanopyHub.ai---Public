# Tutorial Feature Plan

## Goal

Walk a first-time user through the core workflow end-to-end: select a document scope → run a query → read the answer → click a citation to view the source passage in the PDF viewer. The tutorial uses the Hawaii Regional Haze SIP bundle as a concrete, always-present example document.

---

## Prerequisites

### The Hawaii Bundle

The tutorial depends on a specific bundle ("Hawaii Regional Haze SIP") always being present in the system. Two things enforce this:

1. **Protected from deletion** — the backend rejects any DELETE request for a protected bundle or any document within it.
2. **Always ingested** — the Hawaii SIP and its appendices are ingested as part of initial setup (documented in the deployment runbook). The tutorial is meaningless without them.

The protection is controlled by a single env var:

```
PROTECTED_BUNDLE_IDS=uuid-of-hawaii-bundle
```

Multiple bundle IDs can be comma-separated. Documents that belong to a protected bundle are also protected — the deletion check applies to both `DELETE /api/documents/{id}` and `DELETE /api/bundles/{id}`.

**Backend change:** In `documents_api.py` and `bundles_api.py`, before performing a deletion, check whether the target ID (or its `bundle_id`) is in `settings.protected_bundle_ids`. Return `HTTP 403` with a clear message: `"This document is part of the tutorial bundle and cannot be removed."` The ingestion frontend should surface this as a user-readable error rather than a generic failure.

**Config addition** (`shared/config.py`):
```python
# Comma-separated bundle UUIDs that cannot be deleted (used for tutorial demo content).
# Set to the Hawaii SIP bundle ID after first ingestion.
protected_bundle_ids: list[str] = []
```
Pydantic parses comma-separated strings into lists natively with the right field type.

---

## Tutorial Trigger

Since there are no user accounts yet, tutorial state is stored in **localStorage**:

- `tutorial_completed` — set to `"true"` when the user finishes or exits the tutorial. Never shown automatically again on this browser.
- No server-side state needed at this phase.

**Entry points:**
1. **First visit** — on login, if `tutorial_completed` is not set, show a centered welcome modal (not the tutorial itself yet — just an offer). Two buttons: "Start Tutorial" and "Skip for now." "Skip for now" sets `tutorial_completed = "true"` and dismisses.
2. **Replay** — a "?" or "Tutorial" link in the app header (always visible) resets `tutorial_completed` and starts the tutorial from step 1. This is how a user who skipped can come back to it.

---

## Step-by-Step Flow

### UX Pattern: Spotlight + Tooltip

Each step:
- **Darkens** the entire UI with a semi-transparent overlay (`bg-black/50`)
- **Cuts out** a highlighted region (the target element) so it glows through the overlay — implemented with a CSS `box-shadow` trick (large inset shadow on the overlay) or a `clip-path` cutout
- **Attaches a tooltip bubble** to the highlighted element (above, below, or side — whichever fits) with explanatory text and a "Next" / action prompt
- An **"Exit Tutorial"** button is always visible in the top-right corner of the overlay

Steps that wait for user action (gates) do NOT show a "Next" button — instead the tooltip says what to do, and the overlay lifts automatically when the action is detected.

---

### Step 1 — Welcome

**Trigger:** User clicks "Start Tutorial" from the welcome modal.

**Highlight:** None (full overlay, centered modal-style tooltip).

**Text:**
> "Welcome to the SIP Document Analyzer. This tutorial will walk you through querying a real Regional Haze SIP document and finding answers with exact citations. It takes about 2 minutes."

**Action:** "Let's go →" button advances to Step 2.

---

### Step 2 — Explain Document Scope

**Highlight:** The entire left sidebar panel.

**Text:**
> "This is your document library. Before asking a question, you choose your scope — what documents you want to search.
>
> A **document group** searches all documents in a filing together (the main SIP plus all its appendices). A **single document** narrows your search to just that file."

**Visual cue:** Briefly pulse-highlight the Hawaii bundle row, then pulse-highlight one document row beneath it, to show the difference.

**Action:** "Got it →" button advances to Step 3.

---

### Step 3 — Prompt: Select the Hawaii Bundle

**Highlight:** The Hawaii bundle row in the sidebar.

**Text:**
> "Select the **Hawaii Regional Haze SIP** document group to scope your query to the full filing."

**Action:** GATE — wait for the user to click the Hawaii bundle. The tutorial detects scope selection via the existing `QueryScope` state. Advances automatically when `scope.type === 'bundle'` and `scope.bundle_id === hawaiiBundleId`.

---

### Step 4 — Pre-fill the Query

**Highlight:** The query input bar.

**Text:**
> "Now let's ask a question. I've entered a query for you — this is a real question a lawyer might ask about a facility in this SIP."

**Animation:** Typewriter effect — the following query types itself into the input character-by-character at ~30ms/char:

```
For the Puna Power Plant, extract from the document:
1. Was a Four-Factor Analysis of potential emission reduction measures conducted? If so, by whom?
2. What emission reduction measures were analyzed?
3. For each measure, what did the analysis determine regarding the four reasonable progress factors?
4. Which measures were determined to be reasonable and necessary to make reasonable progress?
5. What emission limits or controls were ultimately proposed or required?
Cite the exact page and passage for each finding.
```

After typing completes, tooltip updates to: "Press **Enter** or click the send button to run the query."

**Action:** GATE — wait for query submission. Advances automatically when the query is submitted.

---

### Step 5 — Wait for Answer

**Highlight:** The answer panel / conversation area.

**Text:**
> "The analyzer is searching the document and composing an answer with citations. This usually takes 10–20 seconds for a complex query."

**Action:** GATE — wait for the streaming response to complete (detect `done` SSE event). Advances automatically.

---

### Step 6 — Explain Citations

**Highlight:** The first citation tag in the answer (the `[p. N]` badge on the first source chunk).

**Text:**
> "The answer includes **citation tags** linked to exact passages in the document. Click any citation tag to open the PDF viewer and see the highlighted source text."

**Visual cue:** Pulse the citation tag 2–3 times to draw the eye.

**Action:** GATE — wait for the user to click any citation tag (detect PDF viewer opening). Advances automatically.

---

### Step 7 — Explain the PDF Viewer

**Highlight:** The PDF viewer panel.

**Text:**
> "The PDF viewer jumps directly to the cited page and highlights the passage the answer was drawn from. You can scroll, navigate pages, and verify every claim against the source document."

**Action:** "Got it →" button advances to Step 8.

---

### Step 8 — Explain Follow-up Questions

**Highlight:** The query input bar again.

**Text:**
> "You can continue the conversation. Try a follow-up like:
> *'Which of those measures had the highest compliance cost?'*
> or
> *'Did the state agency agree with the facility's analysis?'*
>
> The analyzer remembers the conversation and can answer in context."

**Action:** "Finish →" button advances to Step 9.

---

### Step 9 — Tutorial Complete

**Highlight:** None (full overlay, centered).

**Text:**
> "You're ready. You can start your own research, or replay this tutorial anytime using the **?** button in the header."

**Action:** "Start researching →" dismisses the tutorial, sets `tutorial_completed = "true"` in localStorage, and leaves the user with the Hawaii bundle selected and the example query answer visible (a useful starting point).

---

## Exit Behavior

The "Exit Tutorial" button (always visible in top-right of overlay) sets `tutorial_completed = "true"` and dismisses immediately. No confirmation dialog — it's a single tap to escape.

---

## Frontend Architecture

### Components

```
query/frontend/src/
├── context/
│   └── TutorialContext.tsx       — step state, advance(), exit(), start()
├── components/tutorial/
│   ├── TutorialOverlay.tsx       — spotlight overlay + tooltip bubble
│   ├── TutorialTooltip.tsx       — positioned bubble with text + optional button
│   ├── TutorialWelcomeModal.tsx  — first-visit offer modal (not part of step flow)
│   └── TypewriterInput.tsx       — animates text into the query input
```

### TutorialContext

```typescript
type TutorialStep = 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | null  // null = inactive

interface TutorialContextValue {
  step: TutorialStep
  start: () => void
  advance: () => void
  exit: () => void
  // Each gate step exposes a callback that the relevant component calls
  // when the waited-for action occurs:
  onScopeSelected: (scope: QueryScope) => void  // Step 3 gate
  onQuerySubmitted: () => void                   // Step 4 gate
  onAnswerComplete: () => void                   // Step 5 gate
  onCitationClicked: () => void                  // Step 6 gate
}
```

Existing components (`Sidebar`, `QueryBar`, `AnswerPanel`, `PdfViewer`) call the relevant tutorial callbacks when their normal actions occur. The tutorial context is the only thing that changes — no tutorial-specific logic bleeds into the core components beyond a single callback call.

### Spotlight Implementation

The overlay is a fixed full-screen div. The "cutout" for the highlighted element is achieved with a large `box-shadow` on a positioned inner div that matches the target element's bounding rect (obtained via `getBoundingClientRect()`). The inner div has a border-radius to round the highlight and a subtle glow ring (`outline: 2px solid #60a5fa`).

```
┌──────────────────────────────────────────┐
│ ░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░ │  ← dark overlay (bg-black/50)
│ ░░░░┌──────────────────┐░░░░░░░░░░░░░░░ │
│ ░░░░│  highlighted     │░░░░░░░░░░░░░░░ │  ← cutout (element shows through)
│ ░░░░│  element         │░░░░░░░░░░░░░░░ │
│ ░░░░└──────────────────┘░░░░░░░░░░░░░░░ │
│ ░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░ │
│              ┌─────────────────┐         │
│              │ tooltip bubble  │         │  ← tooltip (above/below highlight)
│              └─────────────────┘         │
└──────────────────────────────────────────┘
```

### Target Element Registration

Each highlightable element registers itself with the tutorial context via a `data-tutorial-id` attribute:

```tsx
<div data-tutorial-id="document-sidebar"> ...sidebar... </div>
<div data-tutorial-id="hawaii-bundle-row"> ...bundle row... </div>
<input data-tutorial-id="query-input" ... />
```

`TutorialOverlay` reads `document.querySelector('[data-tutorial-id="..."]')?.getBoundingClientRect()` to position the spotlight for the current step. A `ResizeObserver` keeps the position in sync if the layout shifts.

---

## Backend Changes

### Protected Bundle/Document Deletion

**`shared/config.py`** — add:
```python
protected_bundle_ids: list[str] = []
```

**`query/api/documents_api.py`** — in `delete_document`:
```python
doc = next((d for d in service.list_documents() if d.document_id == document_id), None)
if doc and doc.bundle_id and doc.bundle_id in settings.protected_bundle_ids:
    raise HTTPException(status_code=403, detail="This document is part of the tutorial bundle and cannot be removed.")
```

**`query/api/bundles_api.py`** — in `delete_bundle`:
```python
if bundle_id in settings.protected_bundle_ids:
    raise HTTPException(status_code=403, detail="This bundle is used for the tutorial and cannot be removed.")
```

---

## Implementation Tasks

### Phase 1 — Protected bundle (backend, no UI)
- [ ] Add `protected_bundle_ids` to `shared/config.py`
- [ ] Guard `DELETE /api/documents/{id}` in `documents_api.py`
- [ ] Guard `DELETE /api/bundles/{id}` in `bundles_api.py`
- [ ] Surface 403 as a readable error in ingestion frontend's delete flow
- [ ] Set `PROTECTED_BUNDLE_IDS` in ECS env after Hawaii bundle is ingested

### Phase 2 — Tutorial infrastructure
- [ ] `TutorialContext.tsx` — step state machine, gate callbacks, localStorage read/write
- [ ] `TutorialOverlay.tsx` — spotlight + tooltip positioning via `getBoundingClientRect`
- [ ] `TutorialTooltip.tsx` — bubble component (text, optional Next button, Exit button)
- [ ] `TutorialWelcomeModal.tsx` — first-visit offer (shown on login if `tutorial_completed` unset)
- [ ] Add `data-tutorial-id` attributes to sidebar, bundle row, query input, answer panel, PDF viewer, citation tags
- [ ] Wire gate callbacks into `Sidebar` (scope selection), `QueryBar` (submit), `AnswerPanel` (done event), citation tag click

### Phase 3 — Step content + typewriter
- [ ] `TypewriterInput.tsx` — animates a string into a controlled input at configurable speed
- [ ] Implement all 9 step definitions (highlight target, tooltip text, gate or next-button)
- [ ] Pulse animation on target element for Steps 2, 6

### Phase 4 — Replay + polish
- [ ] "?" / Tutorial button in app header
- [ ] Smooth overlay fade in/out transitions
- [ ] Tooltip positioning logic (flip above/below/side to stay in viewport)
- [ ] Test on mobile viewport sizes
