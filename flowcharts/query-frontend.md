# Query Frontend Architecture

Three diagrams covering the component tree, state/data flow, and the desktop vs. mobile layout split.
All code lives in `query/frontend/src/`.

---

## 1 — Component Tree

```mermaid
flowchart TD
    MAIN["main.tsx\nReact root\nProviders: TutorialProvider\nConfigProvider\nPdfViewerProvider"]

    MAIN --> APP["App\nAuth gate:\nnot authenticated → LoginPage\nauthenticated → AuthenticatedApp"]

    APP --> LOGIN["LoginPage\nPassword form\nPOST /api/token"]
    APP --> AUTH["AuthenticatedApp\nuseAuth · useDocuments · useConversation\nuseMediaQuery(≤768px)\nOwns: documents, bundles, messages\nscope, isQuerying"]

    AUTH --> MOBILE_CHECK{"isMobile?"}

    MOBILE_CHECK -->|"No (≥768px)"| DESKTOP["DesktopLayout\nreact-resizable-panels (horizontal)"]
    MOBILE_CHECK -->|"Yes (<768px)"| MOBILE["MobileLayout\nflex-col, h-dvh"]

    DESKTOP --> DSB["Sidebar panel\n(collapsible, 20% default)"]
    DESKTOP --> DMAIN["MainArea panel\n(fills remaining)"]
    DESKTOP --> DPDF["PdfViewer panel\n(shown when viewerState.isOpen)\n40% default"]
    DESKTOP --> DTUT["TutorialOverlay\n(desktop-only)\nTutorialWelcomeModal"]

    DSB --> DLIB["DocumentLibrary\nread-only scope selector\nbundles + documents list"]

    DMAIN --> DCT["ConversationThread\nscrollable, prefetchPdf on sources"]
    DMAIN --> DQB["QueryBar\nagent-mode only\nscope badge · TierSelector\n@mention popover\nTextarea + Send/Stop"]

    DCT --> DMB["MessageBubble (×N)\nuser turn: query bubble\nassistant turn: ThinkingSection\n  + answer card (ReactMarkdown)\n  + inline [Excerpt N] badges\n  + usage badge\n  + SourcePanel\n  + FeedbackBar"]

    DMB --> DSP["SourcePanel\nfiltered source cards"]
    DSP --> DSC["SourceCard (×N)\nclick → openViewer(source)\nor downloadExcelFile()"]

    DQB --> DTIER["TierSelector\nDeep / Analytical / Focused / Quick\nlocalStorage: sip-quality-tier"]
    DQB --> DMPOP["DocumentMentionPopover\n@ typed → filter docs in scope\nkeyboard nav (↑↓ Enter Esc)"]
    DQB --> DMIC["VoiceMicButton\ntap → record audio (MediaRecorder)\nstop → POST /api/voice/transcribe\ntranscript → textarea"]

    MOBILE --> MNAV["Top nav bar\nhamburger → open drawer\napp title"]
    MOBILE --> MCT["ConversationThread (same component)"]
    MOBILE --> MQB["QueryBar mobile=true\nstacked: scope badge above TierSelector\nno keyboard hints"]
    MOBILE --> MDRAWER["Sidebar drawer\nslide-in, translate-x, z-50\nauto-closes on scope pick"]
    MOBILE --> MPDF["PdfViewer full-screen overlay\nz-50\nclosed by ✕ or back gesture\n(History API pushState/popstate)"]
```

---

## 2 — State & Data Flow

```mermaid
flowchart TD
    %% ── Context providers (wrap entire tree) ─────────────────────────────
    subgraph Contexts["React Context Providers (main.tsx)"]
        CTX_TUT["TutorialContext\nstep (1–9 | null)\nshowWelcomeModal\npendingInject\nnotifyX gate callbacks"]
        CTX_CFG["ConfigContext\nGET /api/config on mount\nfeedbackEnabled\nversion (shown in sidebar footer)"]
        CTX_PDF["PdfViewerContext\nviewerState {isOpen, documentId,\npageNumber, highlightText, instanceKey}\nopenViewer(source)\ncloseViewer()"]
    end

    %% ── Hooks owned by AuthenticatedApp ──────────────────────────────────
    subgraph Hooks["Hooks — AuthenticatedApp"]
        H_AUTH["useAuth\nJWT in sessionStorage\nPOST /api/token"]
        H_DOCS["useDocuments\nGET /api/documents\nGET /api/bundles\ndocuments[] · bundles[]"]
        H_CONV["useConversation\nmessages[]\nisQuerying\nsendMessage() — POST /api/agent?stream=true\nstopQuery() · clearConversation()"]
        H_MQ["useMediaQuery\n'(max-width: 768px)'\n→ isMobile"]
    end

    %% ── Shared props (LayoutProps) ───────────────────────────────────────
    LP["LayoutProps\ndocuments · bundles · isLoadingDocuments\nmessages · isQuerying\nscope · onScopeChange\nonSend · onStop · onClear · tutorial"]

    H_DOCS --> LP
    H_CONV --> LP
    CTX_TUT --> LP

    LP --> DESKTOP_L["DesktopLayout"]
    LP --> MOBILE_L["MobileLayout"]

    %% ── SSE streaming flow ───────────────────────────────────────────────
    subgraph SSE["SSE Streaming — useConversation → messages[]"]
        direction LR
        SSE1["event: thinking\n→ toolSteps[]"]
        SSE2["event: sources\n→ message.allSources[]\n→ triggers PDF prefetch"]
        SSE3["event: token\n→ message.answer (streaming)"]
        SSE4["event: usage\n→ message.usage (cost/tokens)"]
        SSE5["event: warning\n→ message.warning (max_turns hit)"]
        SSE6["event: done\n→ isStreaming=false\n→ isLoadingCitations=true\n  while citations load\n→ tutorial.notifyAnswerComplete()"]
    end

    H_CONV --> SSE

    %% ── Citation click flow ──────────────────────────────────────────────
    subgraph CitationFlow["Citation Click Flow"]
        MB["MessageBubble\n[Excerpt N] badge\n(ReactMarkdown a{} component)"]
        MB -->|"PDF source\nopenViewer(source)"| CTX_PDF
        MB -->|"Excel source\ndownloadExcelFile()"| DL["Browser download\nGET /api/documents/{id}/file"]
        CTX_PDF -->|"viewerState.isOpen=true"| PV["PdfViewer\niframe: /api/documents/{id}/file#page=N\ntextHighlighter searches PDF text layer"]
        CTX_PDF -->|"notifyCitationClicked()"| CTX_TUT
    end

    %% ── Tutorial gate flow ───────────────────────────────────────────────
    subgraph TutFlow["Tutorial Gate Steps (desktop only)"]
        direction LR
        T1["Step 1–2\nshow overlay\nNext button"]
        T3["Step 3 (gate)\nwait: notifyScopeSelected"]
        T4["Step 4 (gate)\npendingInject → QueryBar\ntypewriter animation\nwait: notifyQuerySubmitted"]
        T5["Step 5 (gate)\nwait: notifyAnswerComplete\n(isQuerying flips false)"]
        T6["Step 6 (gate)\nwait: notifyCitationClicked"]
        T7["Steps 7–9\nshow overlay\nNext button\nStep 9 → complete()\nlocalStorage tutorial_completed=true"]
        T1 --> T3 --> T4 --> T5 --> T6 --> T7
    end

    CTX_TUT --> TutFlow

    %% ── Quality tier ─────────────────────────────────────────────────────
    subgraph Tier["Quality Tier — QueryBar local state"]
        TS["TierSelector\nDeep / Analytical / Focused / Quick\nRead/write localStorage\n'sip-quality-tier'"]
        TS -->|"tier sent in POST /api/agent body"| H_CONV
    end

    %% ── Scope state ──────────────────────────────────────────────────────
    subgraph ScopeFlow["Scope State — AuthenticatedApp"]
        SC["scope: QueryScope | null\n{type:'document', document_id}\n{type:'bundle', bundle_id}\n{type:'documents', document_ids[]}"]
        SC -->|"passed to"| QBar["QueryBar\nshows scope badge\nclear ✕ → onScopeChange(null)"]
        SC -->|"passed to"| DLib["DocumentLibrary / Sidebar\nshows active selection"]
        SC -->|"included in onSend()"| H_CONV
    end
```

---

## 3 — Desktop vs. Mobile Layout

```mermaid
flowchart TD
    BRANCH{"useMediaQuery\n'max-width: 768px'"}

    BRANCH -->|false ≥768px| DT["DESKTOP LAYOUT\nreact-resizable-panels\nhorizontal Group"]
    BRANCH -->|true <768px| MB["MOBILE LAYOUT\nflex-col, h-dvh\nno resizable panels"]

    subgraph DesktopTree["Desktop — three resizable panes"]
        direction LR
        D1["Sidebar panel\n20% default · 180px min\ncollapsible to 0%\ndrag handle with\ncollapse toggle button"]
        D2["MainArea panel\n300px min\nvertical Group:\n  ConversationThread (top)\n  drag handle\n  QueryBar 28% default"]
        D3["PdfViewer panel\n40% default · 280px min\nconditionally rendered\nwhen viewerState.isOpen"]
        D1 --- D2 --- D3
    end

    subgraph MobileTree["Mobile — single column stack"]
        direction TB
        M1["Top nav bar (shrink-0)\nhamburger button · logo · title"]
        M2["ConversationThread (flex-1 min-h-0)\nfills remaining vertical space"]
        M3["QueryBar (h-44 shrink-0)\nfixed height at bottom"]
        M1 --- M2 --- M3
    end

    subgraph MobileOverlays["Mobile — layered overlays (z-index)"]
        OV1["Backdrop (z-40)\nblack/40 · click to close drawer"]
        OV2["Sidebar drawer (z-50)\nslide-in from left · translate-x-0/-full\nw-[min(288px,85vw)]\nauto-close on scope select\nclose ✕ button in header"]
        OV3["PdfViewer overlay (z-50)\nfixed inset-0 · full-screen\nclosed by ✕ button\nor browser back gesture\n(History API pushState/popstate)"]
    end

    DT --> DesktopTree
    MB --> MobileTree
    MB --> MobileOverlays

    subgraph Diff["Key differences: Desktop vs. Mobile"]
        direction TB
        R1["Tutorial\nBoth: TutorialOverlay + TutorialWelcomeModal rendered\nMobile extra: drawer auto-opens for steps 2–3 (sidebar spotlight)\nMobile extra: query bar expands to h-[55vh] during step 4\nMobile extra: TutorialOverlay z-indices raised above z-50 drawer"]
        R2["Sidebar\nDesktop: persistent panel (collapsible)\nMobile: slide-out drawer (hidden by default)"]
        R3["PDF viewer\nDesktop: third panel, opens inline alongside conversation\nMobile: full-screen overlay, uses History API for back gesture"]
        R4["QueryBar layout\nDesktop: scope badge + TierSelector side-by-side, keyboard hints shown\nMobile: scope badge above TierSelector (flex-col), keyboard hints hidden"]
        R5["QueryBar height\nDesktop: resizable (drag handle, 28% default)\nMobile: h-44 normally · h-[55vh] during tutorial step 4"]
        R6["Scope close\nDesktop: ✕ button in scope badge\nMobile: same, plus drawer auto-closes when scope is picked"]
        R7["data-tutorial-id attributes\nUsed by TutorialOverlay to position spotlights:\n'conversation-area' on ConversationThread\n'query-input' on textarea\n'send-button' on Send button\nUsed on both desktop and mobile"]
    end
```

---

## Key files

| File | Role |
|---|---|
| `src/main.tsx` | Root — mounts providers (Tutorial, Config, PdfViewer) |
| `src/App.tsx` | Auth gate, `AuthenticatedApp`, `DesktopLayout`, `MobileLayout` |
| `src/components/layout/Sidebar.tsx` | App header + DocumentLibrary + version footer |
| `src/components/layout/MainArea.tsx` | Vertical resizable panel: ConversationThread + QueryBar |
| `src/components/conversation/ConversationThread.tsx` | Scrollable message list + PDF prefetch |
| `src/components/conversation/MessageBubble.tsx` | User/assistant turns, ThinkingSection, inline citation badges, SourcePanel, FeedbackBar |
| `src/components/sources/SourcePanel.tsx` | Filtered source cards below answer |
| `src/components/sources/SourceCard.tsx` | Individual citation card (click → PdfViewer or download) |
| `src/components/query/QueryBar.tsx` | Scope badge, TierSelector, @mention popover, textarea, send/stop |
| `src/components/query/TierSelector.tsx` | Deep/Analytical/Focused/Quick toggle; persists to localStorage |
| `src/components/query/DocumentMentionPopover.tsx` | @ mention document picker |
| `src/components/query/VoiceMicButton.tsx` | Tap-to-record mic; POSTs audio to `/api/voice/transcribe`; inserts transcript into textarea |
| `src/components/pdf/PdfViewer.tsx` | PDF.js iframe + text highlighter |
| `src/components/tutorial/TutorialOverlay.tsx` | Step spotlight overlay (desktop only) |
| `src/context/PdfViewerContext.tsx` | Viewer state — avoids prop-drilling through MessageBubble → SourceCard |
| `src/context/TutorialContext.tsx` | 9-step tutorial state machine + gate callbacks |
| `src/context/ConfigContext.tsx` | Feature flags from `GET /api/config` (feedbackEnabled, version) |
| `src/hooks/useConversation.ts` | SSE streaming, messages[], sendMessage(), stopQuery() |
| `src/hooks/useDocuments.ts` | Fetches documents[] and bundles[] from ingestion API |
| `src/hooks/useAuth.ts` | JWT auth, POST /api/token |
| `src/lib/citationPreprocess.ts` | Rewrites `[Excerpt N]` → Markdown links for ReactMarkdown |
