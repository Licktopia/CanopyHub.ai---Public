# Engagement Bar

The engagement bar is a collapsible UI component (`ThinkingSection`) rendered above each assistant response during agentic queries. It shows real-time tool-call progress, rotating engagement phrases, and animated status indicators to keep the user informed while the agent researches and synthesizes an answer.

## Flowchart

```
┌─────────────────────────────────────────────────────────────────────────┐
│                        AGENT QUERY SUBMITTED                           │
└──────────────────────────────┬──────────────────────────────────────────┘
                               │
                               ▼
                    ┌──────────────────────┐
                    │  isStreaming = true   │
                    │  Bar appears (sticky) │
                    │  Phrase: random from  │
                    │  STATUS_LOG pool      │
                    │  Icon: spinning ring  │
                    └──────────┬───────────┘
                               │
                               ▼
                    ┌─────────────────────┐
                    │  TOOL-CALL PHASE    │
                    │                     │
                    │  Every 6s, rotate:  │
                    │  status → pool →    │
                    │  status → pool …    │
                    │                     │
                    │  Pool = educational │
                    │  + personality      │
                    │  + daily theme      │
                    │                     │
                    │  Steps list shows   │
                    │  last 3 tool calls  │
                    └─────────┬───────────┘
                              │
                              │  hasAnswer = true (first answer token)
             ▼
   ┌──────────────────────┐
   │  SYNTHESIS PHASE     │
   │                      │
   │  Icon: equalizer bars│
   │  Immediately show    │
   │  first SYNTHESIZING  │
   │  phrase              │
   │                      │
   │  Every 6s, rotate:   │
   │  synth → pool →      │
   │  synth → pool …      │
   └─────────┬────────────┘
             │
             │  isStreaming = false
             ▼
   ┌──────────────────────┐
   │  CITATION LOADING?   │──── No ───┐
   │  isLoadingCitations  │           │
   └─────────┬────────────┘           │
             │ Yes                    │
             ▼                        │
   ┌──────────────────────┐           │
   │  CITATION PHASE      │           │
   │                      │           │
   │  Icon: pulsing dot   │           │
   │  Phrase: random from  │           │
   │  CITATION_LOADING    │           │
   │  pool                │           │
   │  Bar stays sticky    │           │
   └─────────┬────────────┘           │
             │ isLoadingCitations     │
             │ = false                │
             ▼                        ▼
   ┌──────────────────────────────────────┐
   │  TERMINAL STATE                      │
   │                                      │
   │  stopped = true?                     │
   │    → INTERRUPTION phrase + ⏸ icon    │
   │  stopped = false?                    │
   │    → COMPLETION phrase + ✓ icon      │
   │                                      │
   │  Bar collapses (not sticky)          │
   │  All steps visible when expanded     │
   └──────────────────────────────────────┘
```

## Architecture

### Components

| Component | File | Role |
|---|---|---|
| `ThinkingSection` | `query/frontend/src/components/conversation/MessageBubble.tsx` | Main engagement bar — manages phase transitions, phrase rotation, expand/collapse, animated icons |
| `PhraseDisplay` | Same file | Renders a plain string or `{ text, author }` quote; auto-scales font if text overflows the bar |
| `PhraseIcon` | Same file | Static SVG icon identifying the current phrase's content pool (book, chat bubble, mountain, etc.) |
| `ToolIcon` | Same file | SVG icon per tool type (search for `query_documents`, doc for `list_documents`, lines for others) |
| `engagementContent.ts` | `query/frontend/src/lib/engagementContent.ts` | All phrase pools, sequence builders, daily theme logic, and helper utilities |

### Props

```typescript
interface ThinkingSectionProps {
  steps: ToolStep[]          // Tool calls made by the agent so far
  isStreaming: boolean       // True while the SSE stream is open
  hasAnswer: boolean         // True once the first answer token arrives
  stopped: boolean           // True if the user interrupted streaming
  isLoadingCitations: boolean // True while <citations> block is being parsed
}
```

## Content Pools

The engagement bar draws phrases from multiple themed content pools, each with a distinct purpose:

| Pool | Constant | When shown | Count |
|---|---|---|---|
| **Status log** | `STATUS_LOG_PHRASES` | Tool-call phase (every other phrase) | ~18 |
| **Synthesizing** | `SYNTHESIZING_PHRASES` | Synthesis phase (every other phrase) | ~13 |
| **Citation loading** | `CITATION_LOADING_PHRASES` | Citation parsing phase | ~12 |
| **Educational** | `EDUCATIONAL_PHRASES` | Interleaved during both phases | ~18 |
| **Personality** | `PERSONALITY_PHRASES` | Interleaved during both phases | ~5 |
| **Daily theme** | `TR_THEME`, `RBG_THEME`, `MUIR_THEME`, `LEOPOLD_THEME`, `CARSON_THEME`, `EMERSON_THEME`, `BEYONCE_THEME` | One theme active per day, interleaved | 5–8 each |
| **Completion** | `COMPLETION_PHRASES` | Final state (normal finish) | ~14 |
| **Interruption** | `INTERRUPTION_PHRASES` | Final state (user stopped) | ~11 |

### Mobile variants

On viewports <= 768px, shorter pools are used: `MOBILE_STATUS_PHRASES`, `MOBILE_SYNTHESIZING_PHRASES`, `MOBILE_CITATION_LOADING_PHRASES`, `MOBILE_COMPLETION_PHRASES`, `MOBILE_INTERRUPTION_PHRASES`. No educational/personality/theme rotation on mobile — just functional phrases.

## Phrase Rotation

### Two-layer alternating system

Both the tool-call and synthesis phases use the same pattern: a pre-shuffled sequence that alternates between an "anchor" pool and a mixed "variety" pool.

```
Tool-call:  status[0] → variety[0] → status[1] → variety[1] → …
Synthesis:  synth[0]  → variety[0] → synth[1]  → variety[1] → …

Variety pool = educational + personality + daily theme (shuffled together)
```

This ensures the bar always clearly communicates what the system is doing (status/synth anchors) while keeping it engaging with interleaved variety content.

### Daily theme selection

The daily theme is deterministic per date using a seeded PRNG (`mulberry32` with `hashString(dateString)`). The same theme runs all day across all sessions, but varies day to day across the 7 available themes.

### Rotation timing

- Phrases rotate every **6 seconds** with a **500ms** crossfade
- Synthesis phase starts immediately on first answer token (no wait for next tick)
- Citation phase starts immediately when `isLoadingCitations` flips true

## Animated Status Icons

Three distinct animated icons signal the current processing phase:

| Phase | Icon | CSS |
|---|---|---|
| Tool-call | Spinning dashed ring | `border-dashed border-emerald-500 animate-spin` |
| Synthesis | Three-bar equalizer | Custom `@keyframes equalize` with staggered delays |
| Citation loading | Pulsing dot | `animate-ping` overlay on solid dot |

Terminal states use static icons: checkmark (completion) or pause (interruption).

## Expand/Collapse Behavior

- **While streaming or loading citations**: bar is `sticky top-0 z-10` and auto-expanded; shows last 3 tool steps
- **After completion**: bar collapses automatically, unsticks; when manually expanded shows all steps
- Toggle via click on the header row

## Step Display

Each tool step shows:
- Sequential step number (absolute position, not just visible index)
- Color-coded tool icon (blue search for `query_documents`, slate doc for `list_documents`, amber lines for others)
- Tool name in monospace
- Query text (truncated to 60 chars) if the tool input included a `query` field
- Result summary or "running..." italic text
