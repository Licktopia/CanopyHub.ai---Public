# Quality/Cost Tiers — Implementation Plan

## Overview

Add user-controlled quality/cost tiers to the agent query system. Three tiers
(Deep, Focused, Quick) let lawyers trade thoroughness for speed and cost.
All tiers route through `/api/agent` — the tier controls parameters, not the
endpoint.

## Tier Definitions

| | **Deep** | **Focused** (default) | **Quick** |
|---|---|---|---|
| Synthesis model | Sonnet | Sonnet | Haiku |
| Max turns | 15 | 8 | 1 |
| Default excerpts per tool call | 10 | 5 | 10 |
| top_k_rerank | 15 | 12 | 10 |
| History condensing | No | After turn 3 | N/A |
| Synthesis condensing | No | Yes | N/A |
| Finish nudge | No | At turn 3 | N/A |
| Conversation history | Yes | Yes | Yes |
| Est. cost/query | ~$0.20–0.35 | ~$0.08–0.15 | ~$0.01–0.03 |

## Optimizations

### A. Synthesis Condensing (Focused tier)

**Problem:** Sonnet synthesis receives the full multi-turn conversation (~18.5K avg
input tokens), including Haiku planning text, session query logs, dedup notices,
entity lists, and section outlines.

**Fix:** Before synthesis in Focused tier, rebuild the messages as a clean
`[system, user]` pair:
- System prompt (unchanged)
- User message: all excerpts from `_all_sources` formatted via
  `format_chunks_for_prompt()` + the original user query

**Prerequisite:** `get_page` and `get_surrounding_context` tool results must be
appended to `_all_sources` as numbered excerpts during the agent loop, so their
text is included in the condensed synthesis. Currently these tools return text
that is NOT added to `_all_sources`.

**What gets stripped:** assistant reasoning, session query logs, dedup notices,
`list_entities` results, `get_document_sections` results, `finish_research`
acknowledgment.

**What's preserved:** every excerpt's full text, page numbers, section title,
document name (from `_all_sources`), and the user's original question.

**Estimated savings:** ~35% fewer Sonnet input tokens → ~$0.02/query.

### B. Turn Limits (per tier)

**Fix:** `max_turns` resolved from tier config:
- Deep: 15
- Focused: 8 (nudge at turn 4 to call `finish_research`)
- Quick: 1

Nudge message (injected after turn 4 in Focused):
```
You have used {n} of {max} research steps. If you have sufficient evidence
to answer the question, call finish_research now. Only continue searching
if critical information is still missing.
```

### C. History Condensing (Focused tier, after turn 4)

**Problem:** Every Haiku turn re-sends the full message history. By turn 6,
input is ~20K+ tokens — mostly raw excerpt text from early tool calls.

**Fix:** Before turn 5's `chat()` call, replace older tool result messages
(turns 1–3) with a compact one-line-per-excerpt summary:
```
[Previously retrieved — Excerpts 1–10:
  1. "Hawaii SIP" Page 42–43, Section 4.2
  2. "Hawaii SIP" Page 45, Section 4.3
  ...]
```

Full text remains in `_all_sources` for Sonnet at synthesis time.

**Estimated savings:** ~16.5K fewer tokens on turns 5–8 → ~$0.05/query.

### D. Excerpts per Tool Call (per tier)

**Fix:** Default `n_results` for `query_documents` controlled by tier:
- Deep: 10
- Focused: 7
- Quick: 10

Agent can still override via explicit `n_results` argument (clamped 1–15).
Tier default communicated via system prompt instruction.

### E. Synthesis Model (per tier)

**Fix:** Synthesis `model_tier` resolved from tier config:
- Deep: "heavy" (Sonnet)
- Focused: "heavy" (Sonnet)
- Quick: "light" (Haiku)

## Implementation Steps

### Step 1: TierConfig backend (schema + resolution)

Files: `shared/models/schemas.py`, new `query/tier_config.py`

1. Add `QualityTier` enum to schemas: `deep`, `focused`, `quick`
2. Add `quality_tier: QualityTier = QualityTier.FOCUSED` to `AgentRequest`
3. Create `TierConfig` dataclass with all per-tier parameters
4. Create `resolve_tier(tier: QualityTier) -> TierConfig` function
5. Tests for tier resolution

### Step 2: Agent service uses TierConfig

Files: `query/agent_service.py`

1. `query()` and `stream_query()` resolve `TierConfig` from request
2. Use `tier.max_turns` instead of `self._max_turns`
3. Use `tier.synthesis_model_tier` for synthesis call
4. Use `tier.default_n_results` as default for `query_documents`
5. Inject finish nudge at `tier.nudge_turn` (Focused only)
6. Tests for tier-dependent behavior

### Step 3: get_page / get_surrounding_context → _all_sources

Files: `query/tools/implementations.py`, `query/agent_service.py`

1. Modify `tool_get_page` to return `SourceChunk` objects (or enough metadata
   to construct them) alongside the text result
2. Modify `tool_get_surrounding_context` similarly
3. In `_execute_tool`, append returned chunks to `_all_sources` with continuous
   excerpt numbering
4. Tests

### Step 4: Synthesis condensing (Optimization A)

Files: `query/agent_service.py`

1. Add `_build_condensed_synthesis_messages()` method
2. Builds `[system, user]` from system prompt + `format_chunks_for_prompt(_all_sources)` + original query
3. Used instead of raw `messages` when `tier.synthesis_condensing` is True
4. Tests comparing condensed vs full synthesis message content

### Step 5: History condensing (Optimization C)

Files: `query/agent_service.py`

1. Add `_condense_older_tool_results()` method
2. After `tier.condense_after_turn`, replaces older tool result messages with
   compact excerpt summaries (number, document, page, section — no full text)
3. Called before each `chat()` call in the loop when turn > threshold
4. Tests

### Step 6: Retriever accepts per-request top_k_rerank

Files: `query/retriever.py`

1. `HybridRetriever.retrieve()` accepts optional `top_k_rerank` override
2. Agent service passes `tier.top_k_rerank` to retriever
3. Tests

### Step 7: Frontend tier selector

Files: `query/frontend/src/components/query/QueryBar.tsx`,
       `query/frontend/src/hooks/useConversation.ts`,
       `query/frontend/src/types/api.ts`

1. Add `QualityTier` type to `api.ts`
2. Add `quality_tier` to `AgentRequest` interface
3. Add 3-option toggle component near query bar (Deep / Focused / Quick)
4. Persist selection in `localStorage`
5. Pass `quality_tier` in agent request body

### Step 8: Update cost tracker comment

Files: `shared/cost/tracker.py`

1. Fix the incorrect reranker price comment: "$0.05/1K" → "$0.05/1M"

## Caching Impact

- `_inject_cache_control` logic does NOT change for any tier
- History condensing causes one cache miss on the condensing turn, but the
  reduced token volume more than compensates
- Synthesis condensing produces a `[system, user]` message — same structure as
  simple queries, system prompt cache hit rate unchanged

## Citation Safety

- **All excerpt text preserved in `_all_sources`** — this is the citation
  source of truth
- `get_page` and `get_surrounding_context` text added to `_all_sources`
  (Step 3) so it's available at synthesis
- Synthesis condensing rebuilds from `_all_sources`, same format as
  `/api/query` which already produces accurate citations
- History condensing only affects Haiku routing, which never writes citations
