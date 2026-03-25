# Quality Tier Decision Tree

How the user's selected tier shapes every aspect of an agent query — model choice,
turn limits, retrieval breadth, synthesis strategy, continuation, and cost.
Source: `query/tier_config.py`, `query/agent_service.py`.

## Flow Chart

```mermaid
flowchart TD
    A["User selects tier\nStored in localStorage\nas 'sip-quality-tier'"] --> B{"QualityTier"}

    B --> DEEP["DEEP"]
    B --> ANAL["ANALYTICAL"]
    B --> FOC["FOCUSED (default)"]
    B --> QUICK["QUICK"]

    subgraph "Research Loop"
        DEEP --> D1["max_turns: 15\nnudge_turn: none\nn_results: 10\ntop_k_rerank: 15\nhistory: yes\nhistory_condensing: no\nallow_continuation: yes"]
        ANAL --> A1["max_turns: 8\nnudge_turn: 5\nn_results: 8\ntop_k_rerank: 12\nhistory: yes\nhistory_condensing: yes after turn 3\nallow_continuation: yes"]
        FOC --> F1["max_turns: 4\nnudge_turn: 3\nn_results: 8\ntop_k_rerank: 10\nhistory: yes\nhistory_condensing: no\nallow_continuation: no"]
        QUICK --> Q1["max_turns: 1\nnudge_turn: none\nn_results: 10\ntop_k_rerank: 10\nhistory: no\nhistory_condensing: no\nallow_continuation: no"]
    end

    subgraph "System Prompt"
        D1 --> DP["agent_system_prompt_deep.txt\nExhaustive research strategy\nUp to 15 tool calls expected"]
        A1 --> AP["agent_system_prompt_analytical.txt\nThorough, 3–5 tool calls"]
        F1 --> FP["agent_system_prompt_focused.txt\n2–3 tool calls, be concise"]
        Q1 --> QP["agent_system_prompt_quick.txt\nSingle search + answer"]
    end

    subgraph "Synthesis"
        DP --> DS["synthesis_condensing: NO\nFull multi-turn conversation\nSonnet synthesis"]
        AP --> AS["synthesis_condensing: YES\nClean system+user rebuild\nfrom _all_sources only\nSonnet synthesis"]
        FP --> FS["synthesis_condensing: YES\nClean system+user rebuild\nHaiku synthesis"]
        QP --> QS["synthesis_condensing: NO\nFull messages\nHaiku synthesis"]
    end

    subgraph "Max-turns Exhausted"
        DS --> DD{"Forced synthesis\n+ research_status block"}
        AS --> AD{"Forced synthesis\n+ research_status block"}
        FS --> FD["Forced synthesis\nNo continuation"]
        QS --> QD["Direct synthesis\nNo continuation"]
        DD --> DC2{"Gaps found?"}
        AD --> AC2{"Gaps found?"}
        DC2 -->|Yes| DCY["User sees\n'Continue Researching?'\nbutton"]
        DC2 -->|No| DCN["Answer complete"]
        AC2 -->|Yes| ACY["User sees\n'Continue Researching?'\nbutton"]
        AC2 -->|No| ACN["Answer complete"]
        DCY --> DCR["New agent loop\nwith continuation_preamble\n+ prior sources restored"]
        ACY --> ACR["New agent loop\nwith continuation_preamble\n+ prior sources restored"]
    end

    subgraph "Estimated cost per query"
        DCN --> DCC["~$0.20–0.35\n(+ ~$0.10–0.20 per continuation)"]
        ACN --> ACC["~$0.08–0.15\n(+ ~$0.05–0.10 per continuation)"]
        FD --> FC["~$0.03–0.06"]
        QD --> QC["~$0.01–0.03"]
    end
```

## Tier comparison table

| | **Deep** | **Analytical** | **Focused** | **Quick** |
|---|---|---|---|---|
| Max turns | 15 | 8 | 4 | 1 |
| Nudge at turn | — | 5 | 3 | — |
| Nudge variant | Continuation (softer) | Continuation (softer) | Standard | N/A |
| Default excerpts | 10 | 8 | 8 | 10 |
| top_k_rerank | 15 | 12 | 10 | 10 |
| History condensing | No | After turn 3 | No | N/A |
| Synthesis condensing | No | Yes | Yes | No |
| Synthesis model | Sonnet | Sonnet | Haiku | Haiku |
| Conversation history | Yes | Yes | Yes | No |
| Allow continuation | **Yes** | **Yes** | No | No |
| Est. cost | $0.20–0.35 | $0.08–0.15 | $0.03–0.06 | $0.01–0.03 |

## Continuation: "Continue Researching?"

Deep and Analytical tiers support **continuation** — when the agent exhausts its
max turns without calling `finish_research`, the system forces synthesis but also
asks the model to emit a `<research_status>` block listing specific remaining gaps.

### How it works

1. **Max turns exhausted** — the agent loop ends without `finish_research`.
2. **Forced synthesis** — the system forces a final answer. For condensing tiers
   (Analytical), it uses `synthesis_condensed_forced.txt` which includes the
   `<research_status>` instruction. For non-condensing tiers (Deep), the
   `forced_synthesis.txt` prompt is injected.
3. **Research gaps parsed** — `parse_research_status()` extracts bullet items from
   the `<research_status>` block. If the block says "none" or is empty, no
   continuation is offered.
4. **`ContinuationContext` built** — contains `research_gaps`, `prior_source_chunk_ids`,
   `queries_run`, and `turns_used_prior` (cumulative across continuations).
5. **Frontend shows button** — the SSE stream includes a `continuation_context` event;
   the frontend renders a "Continue Researching?" button.
6. **User clicks continue** — a new agent request is sent with the same query +
   `continuation_context`. The agent gets a fresh set of turns.
7. **Continuation preamble injected** — `continuation_preamble.txt` tells the agent:
   - How many turns were used previously
   - Which queries were already run (do not repeat)
   - Which excerpts are pre-loaded (do not re-retrieve)
   - Which research gaps to prioritize
8. **Prior sources restored** — the `prior_source_chunk_ids` are fetched from the DB
   and pre-populated into `_all_sources` with continuous numbering, so the agent
   can cite them alongside newly retrieved excerpts.

### Nudge variants

Deep and Analytical use softer nudge prompts (`nudge_continuation.txt`,
`final_nudge_continuation.txt`) that don't forbid `get_page` and acknowledge
the user can continue researching:

- **Standard nudge** (Focused): "Call finish_research now."
- **Continuation nudge** (Deep/Analytical): "If you are still filling important gaps
  from your research plan, continue — but prioritize the most valuable remaining
  retrieval."
- **Final continuation nudge**: "...the user will have the option to continue
  researching."

### What tiers do NOT support continuation

Focused and Quick have `allow_continuation: false`. When max turns are exhausted:
- Focused: forced synthesis with standard `forced_synthesis.txt` (no `<research_status>`)
- Quick: direct condensed synthesis (skips the `finish_research` LLM call entirely)

## What "synthesis condensing" means

For Analytical and Focused tiers, rather than replaying the full multi-turn research
conversation at synthesis time, the agent rebuilds a clean `[system, user]` prompt
containing only `_all_sources` (the deduplicated excerpts gathered across all tool calls).
This reduces synthesis input tokens by ~35% without losing any retrieved evidence.

When condensing + continuation are both active (Analytical), the condensed synthesis
uses `synthesis_condensed_forced.txt` instead of `synthesis_condensed_instruction.txt`,
which adds the `<research_status>` instruction.

## Relevant files

| File | Role |
|------|------|
| `query/tier_config.py` | `TierConfig` dataclass + `resolve_tier()` — `allow_continuation` field |
| `query/agent_service.py` | Reads `TierConfig` to shape the loop; builds `ContinuationContext` |
| `query/prompts.py` | `parse_research_status()`, `get_continuation_preamble()`, nudge loaders |
| `query/domain/programs/global/agent_system_prompt_{deep,analytical,focused,quick}.txt` | Per-tier system prompts (+ per-program overrides) |
| `query/runtime_prompts/forced_synthesis.txt` | Forced synthesis instruction with `<research_status>` block |
| `query/runtime_prompts/synthesis_condensed_forced.txt` | Condensed variant with `<research_status>` block |
| `query/runtime_prompts/continuation_preamble.txt` | Injected into user message on continuation |
| `query/runtime_prompts/nudge_continuation.txt` | Softer nudge for continuation tiers |
| `query/runtime_prompts/final_nudge_continuation.txt` | Final-warning nudge for continuation tiers |
| `shared/models/schemas.py` | `ContinuationContext` model |
| `query/frontend/src/components/query/TierSelector.tsx` | Frontend tier picker |
