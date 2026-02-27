# Cost Control Plan

This plan covers two goals: (1) minimizing the tokens consumed by LLM calls, and (2) providing monitoring and visibility into token usage and cost so that the impact of optimizations can be measured over time.

## Background: What Drives Cost

The system makes LLM calls in three contexts, each with a distinct cost profile:

**Query pipeline (QueryService)** — one call per user query: a system prompt (base role + domain glossary + document abbreviations) plus a user message (retrieved chunks + question). The system prompt is rebuilt and re-sent from scratch on every query, even though its content is largely static within a session.

**Agent pipeline (AgentService)** — multiple calls per user query, up to `AGENT_MAX_TURNS` (default 5) tool-calling turns plus one synthesis call. On every turn, LiteLLM sends the full growing message history to the API. The system prompt is identical on every turn but is charged at full price each time. Tool results (retrieved chunk text, up to 15 chunks × ~600 tokens per call) accumulate in the message history and are re-sent on every subsequent turn. This is the highest-cost call pattern in the system.

**Ingestion pipeline (FigureExtractor)** — one vision call per image page and per complex table page during document ingestion. These calls use Haiku with image inputs and are billed against the same API budget. A 300-page SIP with 30 image pages and 10 complex table pages generates 40 Haiku vision calls per document ingestion.

Currently, **no token usage is measured, logged, or reported** anywhere in the system. All cost visibility work requires building the monitoring foundation first.

---

## Strategy 1: Prompt Caching

Anthropic's [prompt caching](https://docs.anthropic.com/en/docs/build-with-claude/prompt-caching) allows a static prefix of the prompt to be served from cache on subsequent calls. A `cache_control: {"type": "ephemeral"}` marker is added to a message content block; subsequent calls whose prompt begins with the same prefix pay ~10% of normal input token cost for that prefix (vs. 125% on the initial cache write, which amortizes quickly). The cache TTL is approximately 5 minutes, but it is a **sliding window** — each cache hit resets the timer, so the cache stays warm indefinitely during active work.

**Minimum cacheable size:** 1024 tokens for Sonnet, **2048 tokens for Haiku.**

**Cache economics (example: 3,000-token system prompt):**
- Without caching, 5-turn agent request: 5 × 3,000 = 15,000 input tokens charged for the system prompt alone
- With caching: 1 cache write (3,750 token-equivalents) + 4 cache hits (4 × 300 = 1,200) = ~4,950 token-equivalents
- Saving: ~67% on the system prompt portion of a 5-turn agent request
- Break-even vs. no caching: achieved on the 3rd call after any cold start

**Where caching applies:**

| Call site | What gets cached | Notes |
|-----------|-----------------|-------|
| `QueryService.query()` / `stream_query()` | System prompt (role + glossary + abbreviations) | Hits on sequential queries to the same document within 5 min |
| `AgentService` — all turns | System prompt — identical on every turn | Largest win: turns 2-5 of every agent request save ~90% on system prompt |
| `FigureExtractor` — after restructuring | Figure/table extraction instructions | See Strategy 3 below |
| Phase 4 entity extraction | Entity taxonomy + extraction instructions | See Strategy 4 below |

**Implementation note (completed):** LiteLLM passes `cache_control` content blocks through to Anthropic's API natively — no extra headers required. The system message is formatted as a content block list in `_inject_cache_control()` in `app/query/llm.py`. A `_is_anthropic_model()` guard ensures the markup is a no-op for other providers (e.g., OpenAI, which caches prefixes automatically). Tool definitions are cached via `cache_control` on the last tool in `TOOL_DEFINITIONS` — LiteLLM preserves this field through its tool transformation.

```python
# Implemented: system message format with 1-hour cache
{
    "role": "system",
    "content": [
        {
            "type": "text",
            "text": system_prompt_text,
            "cache_control": {"type": "ephemeral", "ttl": "1h"}
        }
    ]
}
```

**Cache TTL — two different windows by call site:**

Anthropic offers two TTLs: 5-minute (default, no `"ttl"` field) and 1-hour (`"ttl": "1h"`). The right choice depends on the reuse pattern:

| Call site | TTL | Rationale |
|-----------|-----|-----------|
| `llm.py` — query flow and agent turns | **1-hour** | Lawyers ask questions spaced 5-20 minutes apart across a session; the cache must stay warm between questions |
| `figure_extractor.py` — vision extraction | **5-minute** | All pages in one ingestion job complete within 2-5 minutes; no need for the longer window |

Using 5-minute for ingestion also saves on write cost: Haiku 5-minute write is $1.25/MTok vs. $2.00/MTok for 1-hour (60% premium). Cache reads are 0.1× input rate regardless of TTL. Concretely: `{"type": "ephemeral"}` for ingestion (5-minute default), `{"type": "ephemeral", "ttl": "1h"}` for the query flow.

---

## Strategy 2: Model Tier Discipline (Bug Fix)

The agent uses Haiku for all tool-calling turns and Sonnet only for the final synthesis. This is correct by design. However, there is a bug in the fallback path:

**Bug:** When Claude returns no `tool_calls` on the very first agent turn (i.e., it decides to answer immediately without calling any tools), the code returns that Haiku-generated text directly as the final answer. The lawyer receives a Haiku answer instead of a Sonnet answer.

**Fix (completed):** When the "no tool_calls" branch is hit at any turn, the code now forwards to Sonnet for synthesis instead of returning Haiku's content directly. In `query()` this means an additional `chat(model_tier="heavy", tools=None)` call. In `stream_query()` it delegates to `_sse_stream_final_answer(messages)` — the same path as `finish_research`. The added cost is negligible and identical to the normal `finish_research` path.

---

## Strategy 3: Figure/Table Extraction Restructuring

**Current problem:** `FigureExtractor._extract_page_figures()` and `_extract_page_tables()` structure their messages as:

```
user message: [image (unique per page), extraction instructions (text)]
```

Because the image comes before the static prompt text, and images are unique per page, caching is impossible — the cache key changes on every call.

**Fix (completed):** Restructure to move extraction instructions to a system message:

```
system message: [extraction instructions + cache_control]  ← same for all pages
user message:   [image only]                                ← dynamic, always charged in full
```

With this structure, the system message is identical across all page calls within a document ingestion and across all document ingestions. For a 300-page SIP with 40 vision pages, the system prompt cost drops from 40× full price to 1× cache write + 39× cache hits.

**Cache TTL choice:** Vision extraction uses the **5-minute** window (`{"type": "ephemeral"}`, no `ttl` field), not the 1-hour window used by the query flow. All pages in a single ingestion job finish within 2-5 minutes, so the 5-minute window keeps the cache warm for the entire job. The 1-hour write rate ($2.00/MTok for Haiku) is a 60% premium over the 5-minute rate ($1.25/MTok) with no benefit here — the cache would be cold before the next ingestion starts anyway.

**Cache threshold constraint:** Haiku requires a minimum of 2048 tokens to cache. The current prompts are approximately 300 tokens each — well below the threshold. The fix therefore has two parts:

1. **Restructure** (architecture — ✅ Done): move prompt to system message regardless of caching status; add `_build_vision_messages()` helper shared by both figure and table extraction
2. **Expand** (quality + threshold — ✅ Done, draft): both prompts rewritten with full SIP-specific guidance; token counts confirmed above threshold

The expanded drafts include:
- Guidance for each Regional Haze SIP figure type: visibility trend charts, light extinction composition bar charts (Mm⁻¹ by species), source apportionment charts, emissions inventory charts, geographic maps, RPG/BART comparison charts, Four-Factor cost-effectiveness charts
- Precision standards for all numeric values, units (deciviews, Mm⁻¹, µg/m³, tpy, $/ton), axis labels, legend entries, reference lines, and glidepath notation
- Guidance for each SIP table type: BART determination, Four-Factor Analysis, controls selection, emissions inventory, RPG comparison, visibility impact, cost-effectiveness ranking
- Handling rules for multi-level headers, merged/spanning cells, footnotes, and tables that continue across pages
- Multiple detailed examples with representative SIP values

**Token counts (tiktoken cl100k_base approximation):**
- `figure_extraction.txt`: 3,205 tokens ✅
- `table_extraction.txt`: 3,753 tokens ✅

Both prompts are above Haiku's 2048-token minimum — 5-minute caching now activates.

**Pending lawyer review:** The lawyer knows which specific details matter most for citation purposes and may want to adjust guidance for particular SIP structures encountered in practice. Edit `data/prompts/figure_extraction.txt` and `data/prompts/table_extraction.txt` directly — no code changes required.

---

## Strategy 4: Phase 4 Entity Extraction Architecture

When Phase 4 Task 7 (entity extraction during ingestion) is implemented, it must be built with prompt caching from the start.

The entity extraction pattern is ideal for caching:
- **System message:** entity taxonomy content (`data/domain/entity_taxonomy.yaml`) + extraction instructions. The taxonomy is already ~4,000-5,000 tokens, comfortably exceeding Haiku's 2048-token threshold.
- **User message:** the chunk text to analyze (dynamic, unique per chunk)

A 300-page SIP produces 500+ chunks. With caching, the entity taxonomy system prompt is written to cache once and hit 499+ times — roughly 88% reduction on the system prompt portion of ingestion-time entity extraction.

**Rule for implementation:** Entity extraction calls must use a proper `system` role message (not embed instructions in the user message). The taxonomy YAML content must be injected into the system message before the `cache_control` marker. Do not follow the pre-fix `FigureExtractor` pattern of bundling instructions with dynamic content in a user message.

---

## Strategy 5: Cost Monitoring System

### New module: `app/cost/`

**`app/cost/tracker.py`**

A `UsageRecord` dataclass captures the data from every LiteLLM response:

| Field | Type | Notes |
|-------|------|-------|
| `timestamp` | `datetime` | UTC time of the call |
| `model` | `str` | Full model string (e.g., `anthropic/claude-sonnet-4-6`) |
| `call_type` | `str` | One of: `query`, `stream_query`, `agent_turn`, `agent_synthesis`, `figure_extraction`, `table_extraction` |
| `prompt_tokens` | `int` | Input tokens charged at full rate |
| `completion_tokens` | `int` | Output tokens |
| `cache_read_tokens` | `int` | Input tokens served from cache (charged at ~10%) |
| `cache_write_tokens` | `int` | Input tokens written to cache (charged at ~125%) |
| `cost_usd` | `float` | Calculated cost for this call |
| `document_id` | `str \| None` | Scoping context for cost attribution |
| `query_preview` | `str \| None` | First 80 chars of the user query |

A `CostTracker` class:
- Maintains a **price table** keyed by model ID with per-million-token prices for: input, output, cache-read, cache-write. Covers Sonnet 4.6, Haiku 4.5, and Voyage AI (voyage-law-2, rerank-2.5) for Phase 4.
- On each call: extracts usage from the LiteLLM response object, calculates cost, appends a `UsageRecord` to `data/logs/usage.jsonl` (append-only JSONL, one record per line)
- When `settings.show_cost` is `True`: prints a one-line summary to the console after each call (model, call type, token breakdown, cost)

**`app/cost/stats.py`**

A standalone CLI script (`python -m app.cost.stats`) that reads `usage.jsonl` and reports:
- Total cost (all time, today)
- Cost breakdown by call type (agent turns vs. synthesis vs. single queries vs. ingestion)
- Cost breakdown by model
- Cache hit rate and estimated savings from caching
- Average cost per query
- Most expensive individual calls

**`app/cost/__init__.py`** — exports `CostTracker` and a module-level singleton `cost_tracker`.

### Changes to `app/config.py`

Three new settings:

```python
show_cost: bool = False  # SHOW_COST=true — print cost summary per call to console
cost_log_path: str = "../../data/logs/usage.jsonl"  # COST_LOG_PATH to override
show_cost_in_ui: bool = False  # SHOW_COST_IN_UI=true — surface cost + token badge in the UI
```

### Changes to `app/query/llm.py`

All four call methods (`query`, `stream_query`, `chat`, `stream_chat`) need two changes:

1. **Prompt caching markup:** format the system message as a structured content block with `cache_control` (see Strategy 1 above)
2. **Usage capture:** after each `litellm.completion()` call, extract `response.usage` and call `cost_tracker.record()`. For streaming calls, pass `stream_options={"include_usage": True}` to LiteLLM so usage stats are included in the final streaming chunk. The `call_type` is inferred from the method and `model_tier` parameter: `query()` → `CALL_TYPE_QUERY`, `stream_query()` → `CALL_TYPE_STREAM_QUERY`, `chat(model_tier="light")` → `CALL_TYPE_AGENT_TURN`, `chat(model_tier="heavy")` / `stream_chat()` → `CALL_TYPE_AGENT_SYNTHESIS`. Note: `document_id` and `query_preview` fields are `None` in records written from `llm.py` — the LLM client layer does not have access to business context. These fields are populated only when callers with that context record directly.

### Changes to `app/ingestion/figure_extractor.py`

`_extract_page_figures()` and `_extract_page_tables()` call `litellm.completion()` directly. After each call, extract `response.usage` and call `cost_tracker.record()` with `call_type="figure_extraction"` or `"table_extraction"`.

---

## Strategy 6: UI Cost + Token Usage Display

Surfaces per-query cost and token counts to the user as a small badge below each answer, controlled by `SHOW_COST_IN_UI` (default `false`).

### Architecture

```
cost_tracker.record() → UsageRecord (cost_usd + token fields)
    ↓
LiteLLMClient  (app/query/llm.py)
  • query()        → self._last_call_usage: CallUsage
  • stream_query() → self._last_call_usage  (set at end of generator)
  • chat()         → ChatResult.usage: CallUsage
  • stream_chat()  → self._last_call_usage  (set at end of generator)
    ↓
QueryService / AgentService  (accumulate CallUsage per request)
  • non-streaming: cost + tokens in QueryResponse / AgentResponse
  • streaming:     emits  data: {"type": "usage", ...}  before  done
    ↓
Frontend SSE handler → Message.usage → usage badge in MessageBubble
```

### New data structure: `CallUsage` (in `app/query/llm.py`)

```python
@dataclass
class CallUsage:
    cost_usd: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def __iadd__(self, other): ...       # enables += accumulation across agent turns
    def from_record(cls, rec): ...       # builds from a UsageRecord returned by cost_tracker
```

`ChatResult` gains a `usage: CallUsage` field. `LiteLLMClient` gains `_last_call_usage` (instance variable, set at the end of each streaming generator) and a `last_call_usage` property.

### New API model: `UsageInfo` (in `app/models/schemas.py`)

```python
class UsageInfo(BaseModel):
    cost_usd: float
    prompt_tokens: int
    completion_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
```

`QueryResponse` and `AgentResponse` gain `usage: UsageInfo | None = None`.

### Streaming path: `usage` SSE event

Emitted **after `sources_filter`, before `done`** (must precede `done` because `done` triggers the frontend's `AbortController`):

```
data: {"type": "usage", "cost_usd": 0.001234,
       "prompt_tokens": 1500, "completion_tokens": 200,
       "cache_read_tokens": 800, "cache_write_tokens": 0}
data: {"type": "done"}
```

Only emitted when `settings.show_cost_in_ui` is `True`.

### Agent cost accumulation

`AgentService` resets `_total_usage: CallUsage = CallUsage()` at the start of each request. Usage is accumulated:
- After each tool-routing `chat()` call: `_total_usage += result.usage`
- After the final synthesis `chat()` (non-streaming): `_total_usage += final_result.usage`
- After the final synthesis `stream_chat()` (streaming): `_total_usage += self._llm_client.last_call_usage` (read after the generator loop exits)

The `_build_usage_info()` helper constructs `UsageInfo | None` from `_total_usage` at every `AgentResponse` return point.

### Frontend

| File | Change |
|------|--------|
| `frontend/src/types/api.ts` | `UsageInfo` interface; `SseUsageEvent` type; `usage?` on `QueryResponse` + `AgentResponse` |
| `frontend/src/hooks/useConversation.ts` | `usage?` field on `Message`; `onUsage` callback |
| `frontend/src/api/streaming.ts` | `onUsage?` on `StreamCallbacks`; handles `usage` event |
| `frontend/src/components/conversation/MessageBubble.tsx` | Usage badge rendered after answer, before sources panel |

### Badge display

```
$0.001234 · 1,500 in / 200 out · 800 cached
```

Cache read tokens are shown only when non-zero. Rendered in monospace to keep number columns stable.

---

## Implementation Order

| Step | Component | Dependency | Status | What it delivers |
|------|-----------|------------|--------|-----------------|
| 1 | `app/cost/tracker.py` + `config.py` | None | ✅ Done | Foundation — must exist before any usage capture |
| 2 | `llm.py` — usage capture | Step 1 | ✅ Done | Measurement working immediately; validates price table |
| 3 | `figure_extractor.py` — usage capture | Step 1 | ✅ Done | Ingestion cost visibility |
| 4 | `llm.py` — prompt caching markup + tool caching | Step 2 | ✅ Done | Cache hits visible via `cache_read_tokens` in logs |
| 5 | `agent_service.py` — Sonnet fallback fix | None | ✅ Done | Quality fix: no-tool-calls path now uses Sonnet |
| 6 | `figure_extractor.py` — system message restructure | Step 3 | ✅ Done | Prompt moved to system message with 5-min cache_control; `_build_vision_messages()` shared helper covers both figure and table extraction |
| 7 | Expand `figure_extraction.txt` and `table_extraction.txt` | Step 6 | ✅ Done (draft) | figure: 3,205 tokens; table: 3,753 tokens — both above Haiku's 2048-token threshold; caching now activates; lawyer review pending |
| 8 | `app/cost/stats.py` | Step 2 | ✅ Done | CLI cost report: total cost, by call type, by model, cache hit rate, net savings, top-N most expensive calls |
| 9 | UI cost + token badge (`SHOW_COST_IN_UI`) | Steps 1-2 | ✅ Done | `CallUsage` dataclass threads cost + token counts from LLM methods through service layer; `usage` SSE event; `MessageBubble` badge shows `$X.XXXXXX · Xk in / Xout out (Xk cached)` |

All steps complete. Entity extraction caching (Phase 4 Task 7) requires no separate implementation until Phase 4.

---

## Price Table Reference

Anthropic pricing verified 2026-02-26. Cache write has two rates depending on TTL — we use 1-hour throughout.

| Model | Input ($/MTok) | Output ($/MTok) | Cache Read ($/MTok) | Cache Write 5m ($/MTok) | Cache Write 1h ($/MTok) |
|-------|---------------|----------------|--------------------|-----------------------|------------------------|
| claude-sonnet-4-6 | $3.00 | $15.00 | $0.30 | $3.75 | $6.00 |
| claude-haiku-4-5 | $1.00 | $5.00 | $0.10 | $1.25 | $2.00 |

Voyage AI pricing (for Phase 4, verify at [voyageai.com](https://www.voyageai.com) at implementation time):

| Model | Price |
|-------|-------|
| voyage-law-2 | $0.12 / MTok (input) |
| rerank-2.5 | $0.05 / 1K queries |

The price table in `CostTracker` should be updatable via constants (not hardcoded inline) so prices can be corrected without logic changes.
