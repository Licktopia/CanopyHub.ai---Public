# Agentic Query Loop

The multi-turn tool-calling loop that drives every `/api/agent` request.
Tier selection controls the shape of the loop — see `query/tier_config.py`.

## Flow Chart

```mermaid
flowchart TD
    A["POST /api/agent\nAgentRequest + QualityTier"] --> B["resolve_tier\ntier_config.py:101\nReturns TierConfig frozen dataclass"]
    B --> C["Build system prompt\nprompts.py: build_agent_system_prompt\nLoads per-tier .txt file + glossary injection"]
    C --> D{"include_conversation\n_history?"}
    D -->|Yes — Deep/Analytical/Focused| E["Prepend prior Q&A turns\nto messages list"]
    D -->|No — Quick| F["Fresh messages only"]
    E & F --> G["Start tool-calling loop\ncurrent_turn = 0"]

    G --> H["Call model_light — Haiku\nwith 8 tool definitions\nagent_service.py: _run_loop"]

    H --> I{"Response type?"}

    I -->|tool_use| J{"Which tool?"}
    I -->|text — unexpected mid-loop| K["Log warning, continue"]

    J -->|query_documents| L["HybridRetriever.retrieve\nAppend to _all_sources\nGlobal excerpt numbering"]
    J -->|get_document_sections| M["vector_store.get_document_sections"]
    J -->|list_entities| N["vector_store.get_entity_index\nGroup by entity_type"]
    J -->|query_section| O["Retrieve chunks for a\nspecific section by title"]
    J -->|calculate| P["Evaluate arithmetic\nexpressions"]
    J -->|get_page| Q["vector_store.get_page\nAppend to _all_sources"]
    J -->|get_surrounding_context| R["vector_store.get_surrounding_context\nAppend to _all_sources"]
    J -->|finish_research| S["Research done — exit loop"]

    L & M & N & O & P & Q & R --> T["Append tool_result to messages\ncurrent_turn += 1"]

    T --> U{"current_turn\n== nudge_turn?"}
    U -->|Yes — Analytical turn 5\nFocused turn 3| V["Inject nudge message\nruntime_prompts/nudge.txt"]
    U -->|No| W{"history_condensing\nAND turn > condense_after_turn?\nAnalytical only, after turn 3"}
    V --> W
    W -->|Yes| X["Replace older tool results\nwith compact summaries"]
    W -->|No| Y{"current_turn\n>= max_turns?"}
    X --> Y

    Y -->|No| H
    Y -->|Yes — max turns hit| Z["Inject forced_synthesis.txt\nEmit max_turns_warning SSE\nsuppressed for Quick"]
    Z --> S

    S --> AA{"synthesis_condensing?\nAnalytical + Focused"}
    AA -->|Yes| AB["Rebuild as clean system+user\nfrom _all_sources only\n~35% fewer input tokens"]
    AA -->|No — Deep + Quick| AC["Use full multi-turn\nconversation history"]

    AB & AC --> AD["Call synthesis model\nDeep/Analytical → Sonnet\nFocused/Quick → Haiku"]

    AD --> AE["Stream SSE events\nto frontend\n— answer_chunk\n— sources\n— usage"]
```

## Key design details

**Two model tiers in one request:**
The research loop uses `model_light` (Haiku) for all tool calls — it's cheap and fast at
deciding what to search next. Only the final synthesis step uses `model_heavy` (Sonnet) for
Deep and Analytical tiers. Quick and Focused use Haiku for synthesis too.

**Global excerpt numbering** (`agent_service.py`):
`_all_sources` accumulates unique `SourceChunk` objects across all tool calls in a request.
Excerpt numbering is continuous — first `query_documents` call returns `[Excerpt 1–10]`,
second returns `[Excerpt 11–20]`. Claude can cite any excerpt from any prior call.

**`finish_research` must be last in `definitions.py`** — required for Anthropic's
`cache_control` positioning (the final tool is where the cache breakpoint lands).

**Synthesis condensing** (Analytical, Focused):
Instead of replaying the full multi-turn conversation at synthesis, rebuilds a clean
`[system, user]` pair containing only `_all_sources`. Reduces synthesis input tokens ~35%.

## Relevant files

| File | Role |
|------|------|
| `query/agent_service.py` | The loop itself |
| `query/tier_config.py` | Per-tier parameters |
| `query/tools/definitions.py` | 8 tool schemas for Claude |
| `query/tools/implementations.py` | Tool handler functions |
| `query/prompts.py` | System prompt builder, nudge/forced-synthesis loaders |
| `query/domain/programs/global/agent_system_prompt_{deep,analytical,focused,quick}.txt` | Per-tier system prompts (+ per-program overrides) |
| `query/runtime_prompts/nudge.txt` | Finish-research nudge message |
| `query/runtime_prompts/forced_synthesis.txt` | Injected when max_turns hit |
| `query/api/agent_api.py` | SSE streaming endpoint |
