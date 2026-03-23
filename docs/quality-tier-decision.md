# Quality Tier Decision Tree

How the user's selected tier shapes every aspect of an agent query — model choice,
turn limits, retrieval breadth, synthesis strategy, and cost.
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
        DEEP --> D1["max_turns: 15\nnudge_turn: none\nn_results: 10\ntop_k_rerank: 15\nhistory: yes\nhistory_condensing: no"]
        ANAL --> A1["max_turns: 8\nnudge_turn: 5\nn_results: 5\ntop_k_rerank: 12\nhistory: yes\nhistory_condensing: yes after turn 3"]
        FOC --> F1["max_turns: 4\nnudge_turn: 3\nn_results: 8\ntop_k_rerank: 10\nhistory: yes\nhistory_condensing: no"]
        QUICK --> Q1["max_turns: 1\nnudge_turn: none\nn_results: 10\ntop_k_rerank: 10\nhistory: no\nhistory_condensing: no"]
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

    subgraph "Estimated cost per query"
        DS --> DC["~$0.20–0.35"]
        AS --> AC["~$0.08–0.15"]
        FS --> FC["~$0.03–0.06"]
        QS --> QC["~$0.01–0.03"]
    end
```

## Tier comparison table

| | **Deep** | **Analytical** | **Focused** | **Quick** |
|---|---|---|---|---|
| Max turns | 15 | 8 | 4 | 1 |
| Nudge at turn | — | 5 | 3 | — |
| Default excerpts | 10 | 5 | 8 | 10 |
| top_k_rerank | 15 | 12 | 10 | 10 |
| History condensing | No | After turn 3 | No | N/A |
| Synthesis condensing | No | Yes | Yes | No |
| Synthesis model | Sonnet | Sonnet | Haiku | Haiku |
| Conversation history | Yes | Yes | Yes | No |
| Max-turns warning | Yes | Yes | Yes | No |
| Est. cost | $0.20–0.35 | $0.08–0.15 | $0.03–0.06 | $0.01–0.03 |

## What "synthesis condensing" means

For Analytical and Focused tiers, rather than replaying the full multi-turn research
conversation at synthesis time, the agent rebuilds a clean `[system, user]` prompt
containing only `_all_sources` (the deduplicated excerpts gathered across all tool calls).
This reduces synthesis input tokens by ~35% without losing any retrieved evidence.

## Relevant files

| File | Role |
|------|------|
| `query/tier_config.py` | `TierConfig` dataclass + `_TIER_CONFIGS` dict + `resolve_tier()` |
| `query/agent_service.py` | Reads `TierConfig` to shape the loop |
| `query/domain/programs/global/agent_system_prompt_{deep,analytical,focused,quick}.txt` | Per-tier system prompts (+ per-program overrides) |
| `query/frontend/src/components/query/TierSelector.tsx` | Frontend tier picker |
