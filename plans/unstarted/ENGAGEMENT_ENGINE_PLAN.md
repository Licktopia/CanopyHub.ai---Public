# SIP Document Analyzer: Engagement Engine

## Purpose

Reduce perceived latency and build user connection during RAG operations by displaying rotating content while the system is working. Subtle product branding.

**Guardrails are out of scope — see `GUARDRAILS_PLAN.md`.**

---

## Framework (Settled)

### Location
Single location: the `ThinkingSection` header in `MessageBubble.tsx`. No second element. The existing header row is the engagement surface.

**Current header:** `[›] [🐿️] [Analyzing...] [(3 steps)]`
**Target header:** `[›] [phrase or turbulence meter label] [(3 steps)]`

- Remove the squirrel emoji
- Replace the single cycling gerund with full phrases
- The step counter stays
- If longer phrases break the layout, shorten them — iterate in the browser

### Two Phases
The component already distinguishes these; the engagement engine uses the same split.

| Phase | `isSynthesizing` | What's happening |
|---|---|---|
| `tool_calls_processing` | `false` | Vector search, BM25, reranking, tool calls |
| `streaming_synthesis` | `true` | LLM is generating the answer |

### Turbulence Meter (tool_calls only — Option A)
During `tool_calls_processing`, phrase rotation runs freely for the first 0–3s. At each elapsed-time threshold, the meter label **locks in** and stays until the next threshold or the phase changes. Rotation does not resume while the meter is active.

Each tier is assigned a fixed stylistic register — the escalation arc is always formal → bureaucratic → procedural → absurdist, which gives the joke consistency and punch. Within each tier, 2–3 options provide session-to-session variety; one is picked randomly when the threshold is hit.

| Elapsed | Register | Options |
|---|---|---|
| 0–3s | — | rotation active (status_log phrases) |
| 4–8s | Administrative | `ROUTING FOR INTERNAL REVIEW` / `AWAITING SIGNATURE` |
| 9–15s | Bureaucratic | `ADMINISTRATIVE BACKLOG` / `PENDING INTERAGENCY REVIEW` |
| 16–30s | Process depth | `DEEP IN THE ADMINISTRATIVE RECORD` / `COMPLETENESS DETERMINATION PENDING` / `AWAITING REGIONAL OFFICE CONCURRENCE` |
| 30s+ | Absurdist | `AWAITING COMMENT ON THE COMMENTS` / `ADDITIONAL INFORMATION REQUESTED ON THE ADDITIONAL INFORMATION` |

When the phase switches to `streaming_synthesis`, the meter resets and synthesis rotation begins regardless of elapsed time.

### Rotation Timing
- Current: 15 seconds — too slow
- Target: **4–6 seconds** per phrase
- Fade transition: keep existing 250ms fade-out/fade-in

### Completion Message
When streaming ends, instead of "Done", show a randomly selected phrase from the **completion pool**. This is a one-time draw per query — not cycling.

### Randomization & Daily Theme
Two-layer content system:

**Main pool** (~50 items): always active. The date string seeds the shuffle so a user sees a consistent sample throughout the day rather than different phrases on every click.

**Daily themes** (5 to start, grows over time): each theme has 5–8 items. The date maps to a theme index — one theme is "active" per day. On each rotation, **one item is always drawn from the active theme** (guaranteed), the rest come from the main pool. Users who do many queries in a day will notice the thematic thread; light users may not, and that's fine.

Theme rotation: with 5 themes each theme recurs ~73 days/year. Adding themes reduces recurrence frequency.

**Starting themes:** Theodore Roosevelt, Ruth Bader Ginsburg, John Muir, Aldo Leopold, Rachel Carson
William O. Douglas is a strong candidate for theme 6 when the library grows.

**Status log phrases**: fully random — short enough that repetition doesn't register, no seed needed.

---

## Content Architecture

### Buckets and Phase Assignment

Rather than a flat 40/30/30, content is assigned per phase based on what fits the moment:

**`tool_calls_processing` — rotation window (0–3s only)**
- Heavy `status_log`: grounding, transparency — user wants to see the system working
- Light personality: one or two phrases max, keep it subtle here

**`streaming_synthesis` — full rotation**
- `educational`: domain-appropriate facts reinforce that the tool knows its subject — weighted heaviest
- `personality`: wry, light — weighted lighter than educational to avoid wearing thin
- `status_log`: minimal or none — retrieval is done, mechanical phrases feel out of place here

**`completion`**: small curated pool, drawn once when streaming ends

### Target Library Size
**~50 items in the main pool** + **5–8 items per theme**. The main pool needs enough volume for daily variety (Approach 1 requires breadth). Quality still trumps quantity — fill placeholders with good content, not filler.

### Quote Formatting
Quotes are structurally different from other phrases — they carry both `text` and `author` fields and need two-part rendering:

```
"Real change, enduring change, happens one step at a time."
                                        — Ruth Bader Ginsburg
```

- Quote text: italic, wrapped in `"` `"`, `text-slate-600`
- Attribution: `— Author`, smaller/dimmer, `text-slate-400 text-xs`, appended inline or on a second line
- **Data shape**: all other phrases are plain `string`; quotes are `{ text: string, author: string }`
- The header renderer needs to handle both shapes
- Layout note: quotes may wrap to two lines — test in browser; header may need a small `min-height` or `flex-col` to accommodate

---

## Content (Placeholder — Refine After Seeing in Context)

Content is seeded from the brainstorm. Gaps are marked `[PLACEHOLDER]`. All content should be reviewed against the live UI before finalizing — words look different on screen.

---

### Main Pool

The main pool is always active. Target ~50 items across three buckets.

#### tool_calls_processing — status_log
Shown during the 0–3s rotation window before the turbulence meter locks in.

- "Executing semantic similarity search across the local knowledge base."
- "Re-ranking retrieved document segments for query relevance."
- "Cross-referencing technical amendments with the primary administrative record."
- "Resolving document structure to surface relevant sections."
- "Scanning for evidence of federal approval status in the official record."
- "Filtering retrieved segments by confidence score."
- "Chunking high-density text for vector-space indexing."
- "Mapping jurisdictional overlaps in the administrative record."
- "Isolating the most relevant passages from the document record."
- "Correlating query terms with the indexed knowledge base."

#### streaming_synthesis — educational
Seeded by date for daily consistency.

- "Lichens are nature's air sensors — they disappear when sulfur dioxide levels get too high."
- "The Clean Air Act was the first major environmental law to include a provision for citizen suits."
- "The 'Great Smog of London' in 1952 was a primary catalyst for modern air quality regulations worldwide."
- "'Class I' areas include National Parks over 6,000 acres, granting them the highest air protection."
- "Rachel Carson's Silent Spring is credited with launching the modern environmental movement in 1962."
- "Before the EPA was created in 1970, environmental regulation was spread across dozens of separate agencies."
- "Sea Otters hold hands while they sleep so they don't drift away."
- "In every walk with nature, one receives far more than he seeks." — John Muir
- "The environment is where we all meet; where we all have a mutual interest; it is the one thing all of us share." — Lady Bird Johnson
- "The more clearly we can focus our attention on the wonders and realities of the universe about us, the less taste we shall have for destruction." — Rachel Carson
- "Conservation is a cause that has no end. There is no point at which we will say, 'Our work is finished.'" — Rachel Carson
- "The Regional Haze Rule, first published in 1999, requires states to develop long-term plans to restore natural visibility in 156 Class I federal areas."
- "The 1970 Clean Air Act passed the Senate 73-0 — one of the most bipartisan votes in Congressional history."
- "The Donora, Pennsylvania smog disaster of 1948 killed 20 people and sickened half the town — a turning point in American awareness of air pollution."
- "The 1990 Clean Air Act Amendments created the acid rain cap-and-trade program, which reduced SO₂ emissions by more than 90% from 1990 levels."
- "PM2.5 — fine particulate matter smaller than 2.5 micrometers — can penetrate deep into the lungs and enter the bloodstream."
- { text: "In wilderness is the preservation of the world.", author: "Henry David Thoreau" }
- { text: "Destroying a tropical rainforest for profit is like burning all the paintings of the Louvre to cook dinner.", author: "Edward O. Wilson" }

#### streaming_synthesis — personality
Fully random.

- "I've summarized the 400 pages. You're welcome, bestie."
- "I've read the footnotes so you don't have to."
- "Translating 'Non-Attainment' into 'This air quality is definitely not the vibe.'"
- "Double shot of clarity."
- "Powered by dark roast."
- "Let me cook."
- "Checking the vibes of the 1970 Clean Air Act. It's 'Vintage.'"
- "Doing the reading so you can do the lawyering."
- "This document did not come with a map. I'm making one."
- "Finding the needle in a 400-page haystack."
- "SIP happens. Let's make sense of it."

#### completion pool
Drawn once when streaming ends. Small, curated — every phrase must land.

- "Summary complete. Slay the day."
- "Nine out of Ten Park Rangers think you're doing a great job."
- "I've read the footnotes so you don't have to. You're welcome."
- "Double shot of clarity, delivered."
- "The record has been read. The rest is yours."
- "Go get 'em, counselor."
- "The documents have been digested. Bon appétit."
- "Analysis complete. Now go make the argument."

---

### Daily Themes

One theme is active per day. On each rotation, exactly one item is drawn from the active theme and shown alongside main pool content.

#### Theme 1 — Theodore Roosevelt
Quotes:
- { text: "The conservation of natural resources is the fundamental problem. Unless we solve that problem, it will avail us little to solve all others.", author: "Theodore Roosevelt" }
- { text: "Here is your country. Cherish these natural wonders, cherish the natural resources, cherish the history and romance as a sacred heritage.", author: "Theodore Roosevelt" }
- { text: "I recognize the right and duty of this generation to develop and use the natural resources of our land; but I do not recognize the right to waste them.", author: "Theodore Roosevelt" }
- { text: "The nation behaves well if it treats the natural resources as assets which it must turn over to the next generation increased and not impaired in value.", author: "Theodore Roosevelt" }
- { text: "Far and away the best prize that life has to offer is the chance to work hard at work worth doing.", author: "Theodore Roosevelt" }

Facts:
- "Theodore Roosevelt set aside more federal land for conservation than all previous presidents combined — 230 million acres."
- "Roosevelt established 5 National Parks, 18 National Monuments, and 150 National Forests during his presidency."
- "Roosevelt created the U.S. Forest Service in 1905, appointing Gifford Pinchot as its first chief — establishing that conservation required professional scientific management."

#### Theme 2 — Ruth Bader Ginsburg
Quotes (real, verifiable):
- { text: "Fight for the things that you care about, but do it in a way that will lead others to join you.", author: "Ruth Bader Ginsburg" }
- { text: "Real change, enduring change, happens one step at a time.", author: "Ruth Bader Ginsburg" }
- { text: "Reacting in anger or annoyance will not advance one's ability to persuade.", author: "Ruth Bader Ginsburg" }
- { text: "Women belong in all places where decisions are being made.", author: "Ruth Bader Ginsburg" }

Facts:
- "Ruth Bader Ginsburg served on the D.C. Circuit Court of Appeals — the same court that hears most EPA regulatory challenges — before her appointment to the Supreme Court."
- "Her dissents were so forceful they directly inspired legislation — the Lilly Ledbetter Fair Pay Act passed in 2009 in direct response to one."

Personality:
- "RBG did 20 push-ups a day into her 80s. This tool is doing the equivalent right now."


#### Theme 3 — John Muir
Quotes:
- { text: "The mountains are calling and I must go.", author: "John Muir" }
- { text: "When we try to pick out anything by itself, we find it hitched to everything else in the Universe.", author: "John Muir" }
- { text: "The clearest way into the Universe is through a forest wilderness.", author: "John Muir" }
- { text: "God has cared for these trees, saved them from drought, disease, avalanches, and a thousand tempering tempests and floods; but he cannot save them from fools.", author: "John Muir" }

Facts:
- "John Muir founded the Sierra Club in 1892, which has been a leading voice in environmental litigation ever since."
- "Muir's camping trip with President Roosevelt in Yosemite in 1903 directly influenced the protection of 148 million acres of forest reserves."
- "In every walk with nature, one receives far more than he seeks." is already in the main pool — omit here to avoid duplication on Muir theme days.

#### Theme 4 — Aldo Leopold
Quotes:
- { text: "A thing is right when it tends to preserve the integrity, stability, and beauty of the biotic community. It is wrong when it tends otherwise.", author: "Aldo Leopold" }
- { text: "We abuse land because we regard it as a commodity belonging to us. When we see land as a community to which we belong, we may begin to use it with love and respect.", author: "Aldo Leopold" }
- { text: "There are some who can live without wild things and some who cannot.", author: "Aldo Leopold" }
- { text: "Conservation is a state of harmony between men and land.", author: "Aldo Leopold" }

Facts:
- "Aldo Leopold helped establish the first designated wilderness area in the US — the Gila Wilderness in New Mexico — in 1924, decades before wilderness protection became federal law."
- "Leopold's A Sand County Almanac (1949) introduced the 'land ethic' — the idea that humans are members of, not rulers over, the natural community."

#### Theme 5 — Rachel Carson
Note: Carson has quotes in the main pool. Theme items here are distinct — no duplication. On her theme days she appears via both channels, which is intentional.

Quotes:
- { text: "Those who contemplate the beauty of the earth find reserves of strength that will endure as long as life lasts.", author: "Rachel Carson" }
- { text: "The human race is challenged more than ever before to demonstrate our mastery — not over nature but of ourselves.", author: "Rachel Carson" }

Facts:
- "Silent Spring's documentation of DDT's effects on bird populations directly led to the pesticide's ban in 1972 and was a catalyst for the creation of the EPA."
- "Carson testified before Congress in 1963, defending Silent Spring's findings against a $250,000 PR campaign mounted by the chemical industry."
- "Before Silent Spring, Rachel Carson wrote three celebrated books about the ocean — establishing her as one of America's great nature writers before she became its most influential environmental voice."

#### Theme 6 — Ralph Waldo Emerson
Quotes:
- { text: "In the woods, we return to reason and faith.", author: "Ralph Waldo Emerson" }
- { text: "The creation of a thousand forests is in one acorn.", author: "Ralph Waldo Emerson" }
- { text: "Nature always wears the colors of the spirit.", author: "Ralph Waldo Emerson" }
- { text: "The earth laughs in flowers.", author: "Ralph Waldo Emerson" }

Facts:
- "Emerson's essay Nature (1836) launched American transcendentalism — the philosophical movement that directly seeded the conservation ethic."
- "Emerson was Henry David Thoreau's mentor; Thoreau's Walden, dedicated to that friendship, became foundational to the environmental movement."

#### Theme 7 (future) — William O. Douglas
- [PLACEHOLDER] — Supreme Court Justice and fierce environmentalist, author of "A Wilderness Bill of Rights"; direct legal lineage to this tool's subject matter

---

## Content Quality Rules

- **No fake quotes attributed to real historical figures** — risks undermining trust in a legal tool
- **Animal facts** (sea otters, puffins) are charming but peripheral; keep only if they fit naturally
- **Gen Z slang** ("bestie," "slay," "vibe") — use sparingly; ages faster than dry wit
- **Coffee humor** — wry and broadly relatable; good for this audience
- Environmental and regulatory facts are the strongest content — domain-appropriate and add genuine value

---

## Implementation Notes (for when coding begins)

The existing `ThinkingSection` component already has:
- Phase detection (`isSynthesizing` prop)
- Two word pools switching on phase change
- 250ms fade transition on word swap
- `useEffect` cycling with `setInterval`

Changes needed:
- Replace `TOOL_WORDS` / `STREAM_WORDS` (single gerunds) with phrase arrays per bucket — two content shapes: plain `string` and `{ text: string, author: string }` for quotes
- Add elapsed-time tracking (`useRef` for start time, checked on interval) to implement turbulence meter takeover; each tier has a small array of options — pick one randomly on threshold entry, lock it in until next threshold
- Replace "Done" with random draw from completion pool
- Add daily-seed randomization for educational content (seed with `new Date().toDateString()`)
- Remove squirrel emoji (`animate-bounce` span)
- Adjust cycle interval from 15000ms → ~4000–6000ms
- Delete unused `StreamingIndicator.tsx`
