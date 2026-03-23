# Prompt Architecture

How prompts are assembled for the ingestion and query pipelines.

---

## Ingestion Prompts

Three types of LLM calls are made during ingestion, each with its own prompt:

### 1. Figure Extraction

Called for each page that may contain a figure. The prompt instructs Claude Vision to describe the figure in prose suitable for legal citation.

```mermaid
flowchart TD
    A["FigureExtractor.extract_figures(program)"] --> B["_load_figure_prompt(program)"]
    B --> C{"programs/{program}/\nfigure_extraction.txt\nexists?"}
    C -- Yes --> D["Load program-specific\nfigure prompt"]
    C -- No --> E["Load global fallback\nprograms/global/figure_extraction.txt"]
    D --> F["Thread pool: one task per page"]
    E --> F
    F --> G["_extract_page_figures(img_bytes, page_num, prompt)"]
    G --> H[["LLM call\n[system: figure_prompt]\n[user: base64 image]"]]
    H --> I["Returns list of figure descriptions"]
```

### 2. Table Extraction

Called for complex tables (merged cells, multi-level headers) flagged during PDF parsing.

```mermaid
flowchart TD
    A["FigureExtractor.extract_complex_tables(program)"] --> B["_load_table_prompt(program)"]
    B --> C{"programs/{program}/\ntable_extraction.txt\nexists?"}
    C -- Yes --> D["Load program-specific\ntable prompt"]
    C -- No --> E["Load global fallback\nprograms/global/table_extraction.txt"]
    D --> F["Thread pool: one task per page"]
    E --> F
    F --> G["_extract_page_tables(img_bytes, page_num, prompt)"]
    G --> H[["LLM call\n[system: table_prompt]\n[user: base64 image]"]]
    H --> I["Returns table as structured text"]
```

> **Note:** Both figure and table prompts are loaded **once before** the thread pool is started so all pages share a single Anthropic prompt cache entry, minimising cost.

### 3. Document Summary

Called after chunking to generate a one-paragraph summary stored in the document registry.

```mermaid
flowchart TD
    A["ingestion_service._generate_summary(chunks, document_name, program)"] --> B{"programs/{program}/\ndocument_summary.txt\nexists?"}
    B -- Yes --> C["Load program-specific\nsummary prompt template"]
    B -- No --> D["Load global fallback\nprograms/global/document_summary.txt"]
    C --> E["template.format(document_name, sample_text)"]
    D --> E
    E --> F[["LLM call\n[user: formatted prompt]"]]
    F --> G["Returns summary string\nstored in document registry"]
```

### 4. Entity Extraction

Called at ingestion time to extract named entities (facilities, Class I areas, pollutants, etc.) for the `list_entities` agent tool.

```mermaid
flowchart TD
    A["EntityExtractor.__init__(program)"] --> B["_load_taxonomy(program)"]
    B --> C{"programs/{program}/\nentity_taxonomy.yaml\nexists?"}
    C -- Yes --> D["Load program-specific\ntaxonomy"]
    C -- No --> E["Load global fallback\nprograms/global/entity_taxonomy.yaml"]
    D --> F["Build system prompt\nfrom entity type definitions"]
    E --> F
    F --> G["EntityExtractor.extract_entities(chunks)"]
    G --> H[["LLM call per batch\n[system: taxonomy prompt]\n[user: chunk text × 10]"]]
    H --> I["Returns entity mentions\nstored in vector store"]
```

### File Locations

| File | Purpose |
|------|---------|
| `ingestion/domain/programs/global/figure_extraction.txt` | Default figure description prompt |
| `ingestion/domain/programs/global/table_extraction.txt` | Default table extraction prompt |
| `ingestion/domain/programs/global/document_summary.txt` | Default document summary prompt template |
| `ingestion/domain/programs/global/entity_taxonomy.yaml` | Default entity type definitions (12 types) |
| `ingestion/domain/programs/{program}/figure_extraction.txt` | Program-specific figure prompt (overrides global) |
| `ingestion/domain/programs/{program}/table_extraction.txt` | Program-specific table prompt (overrides global) |
| `ingestion/domain/programs/{program}/document_summary.txt` | Program-specific summary prompt (overrides global) |
| `ingestion/domain/programs/{program}/entity_taxonomy.yaml` | Program-specific entity types (overrides global) |

---

## Example — Regional Haze SIP Ingestion

**Scenario:** A user uploads `Hawaii_Regional_Haze_SIP_2024.pdf` into a bundle tagged `program = regional_haze`.

### File resolution at ingestion time

| Step | Lookup path | Resolved file |
|------|-------------|---------------|
| Figure prompt | `programs/regional_haze/figure_extraction.txt` → ✅ exists | `ingestion/domain/programs/regional_haze/figure_extraction.txt` |
| Table prompt | `programs/regional_haze/table_extraction.txt` → ✅ exists | `ingestion/domain/programs/regional_haze/table_extraction.txt` |
| Document summary | `programs/regional_haze/document_summary.txt` → ✅ exists | `ingestion/domain/programs/regional_haze/document_summary.txt` |
| Entity taxonomy | `programs/regional_haze/entity_taxonomy.yaml` → ✅ exists | `ingestion/domain/programs/regional_haze/entity_taxonomy.yaml` |

All four use regional-haze-specific files — the global fallbacks are not reached.

### What entity extraction sees

The entity taxonomy loaded for this document defines types like `FACILITY`, `CLASS_I_AREA`, `POLLUTANT`, `BART_SOURCE`, `CONTROL_TECHNOLOGY`, etc. The system prompt sent to Haiku for each batch of 10 chunks looks like:

```
You are extracting named entities from Regional Haze SIP documents.

Entity types to extract:
  FACILITY — Industrial facilities subject to BART or four-factor analysis
  CLASS_I_AREA — Mandatory Class I federal areas (national parks, wilderness areas)
  POLLUTANT — Air pollutants addressed in the SIP (NOx, SO2, PM10, PM2.5, etc.)
  ...

For each chunk, return a JSON list of { entity_type, entity_name, ... }.
```

---

## Example — Regional Haze SIP Query (Focused tier)

**Scenario:** User has selected the Hawaii Regional Haze bundle and asks:
> *"What is the BART determination for Puna Power Plant?"*

### File resolution at query time

| Component | Lookup path | Resolved file |
|-----------|-------------|---------------|
| Agent base prompt | `programs/regional_haze/agent_system_prompt_focused.txt` → ✅ exists | `query/domain/programs/regional_haze/agent_system_prompt_focused.txt` |
| Glossary | `programs/regional_haze/glossary.yaml` → ✅ exists | `query/domain/programs/regional_haze/glossary.yaml` |
| Program context | `programs/regional_haze/prompt_context.txt` → ✅ exists | `query/domain/programs/regional_haze/prompt_context.txt` |
| Prompt sections | always global | `query/domain/programs/global/prompt_sections.yaml` |

### Assembled system prompt (structure)

```
[Base prompt — regional_haze / focused]
You are a legal research assistant specializing in Clean Air Act compliance
and State Implementation Plans (SIPs), particularly Regional Haze SIPs.
You have particular expertise in: BART determinations, Four-Factor Analysis,
reasonable progress goals, ...

You are in FOCUSED research mode. You have a few turns to gather evidence...

CITATION RULES: ...

DOMAIN REFERENCE:
SIP: A state's plan for implementing Clean Air Act requirements, submitted to
EPA for approval. Regional Haze SIPs must address BART, reasonable progress...
BART: An analysis of potential emission reduction measures evaluated against
the five statutory BART factors under 42 USC 7491(g)(2)...
Four-Factor Analysis: An analysis of potential emission reduction measures
evaluated against the four statutory "reasonable progress" factors...
Class I Area: ...

DOCUMENT-SPECIFIC ABBREVIATIONS:
HREMD: Hawaii Regional Emissions Monitoring Database
PUNA: Puna Power Plant (geothermal facility, Hawaii County)
...

RELATED DOCUMENTS IN THIS FILING:
The following documents are part of the same SIP proceeding and may be cited
in the excerpts below:
- Hawaii Regional Haze SIP 2024 [master] — document_id: abc123
- Appendix A — Emissions Inventory [appendix] — document_id: def456
...

REGULATORY PROGRAM CONTEXT:
REGULATORY PROGRAM: Regional Haze
These documents concern Regional Haze State Implementation Plans (SIPs) under
42 USC 7491 and 40 CFR 51.308-309. Key analytical frameworks in these
documents include BART determinations, Four-Factor Analysis for reasonable
progress, and long-term strategies to reduce visibility impairment at Class I
areas (national parks and wilderness areas)...
```

### Entities at query time

Named entities extracted during ingestion surface in two ways:

- **Chunk metadata** — each excerpt returned by `query_documents` carries `entity_mentions` (e.g. `FACILITY: Puna Power Plant`, `POLLUTANT: SO₂`, `CLASS_I_AREA: Hawaii Volcanoes National Park`). The agent sees these alongside the chunk text and can use them to sharpen follow-up queries.
- **`list_entities` tool** — for broader questions ("list all BART sources in this SIP"), the agent calls `list_entities(entity_type="FACILITY")` directly against the entity index built at ingestion time, without needing to search chunks.

For the Puna BART query the agent goes straight to `query_documents` (the facility name is already known), but the returned excerpts will still carry entity metadata confirming `BART_SOURCE: Puna Power Plant`.

### Agent loop trace (Focused, max 4 turns)

```
Turn 1 — tool call:
  query_documents("Puna Power Plant BART determination emission limits control technology")
  → returns Excerpts 1–8 covering the BART analysis section
     each excerpt includes entity_mentions, e.g.:
       FACILITY: Puna Power Plant
       POLLUTANT: SO₂, H₂S
       CLASS_I_AREA: Hawaii Volcanoes National Park

Turn 2 — tool call (nudge injected before this turn):
  [System note: You have used 2 of 3 research steps. Call finish_research now
   unless critical information is clearly still missing...]

  query_documents("Puna Power Plant BART NOx SO2 emission limits selected technology")
  → returns Excerpts 9–12 with the final BART determination table

Turn 3 — tool call:
  finish_research()
  → triggers synthesis

Synthesis (condensed):
  Rebuild as clean [system, user] from _all_sources (Excerpts 1–12)
  + "INSTRUCTION: The research phase is complete — all relevant excerpts are
     provided above. Write your final cited answer now. Do NOT call any tools."
  → Final LLM call → streamed answer with inline [Excerpt N] citations
```

---

## Query Prompts

All queries go through `AgentService`. The prompt is assembled in two stages: **system prompt construction** at the start of each request, and **runtime injections** during the agent loop.

### Agent System Prompt Construction

The system prompt is assembled from a base text (tier + program specific) plus dynamic domain sections appended at request time.

```mermaid
flowchart TD
    A["build_agent_system_prompt(\n  domain_glossary,\n  document_abbreviations,\n  bundle_context,\n  quality_tier,\n  program_context,\n  program\n)"] --> B["_load_agent_system_prompt(tier, program)"]

    B --> C{"programs/{program}/\nagent_system_prompt_{tier}.txt\nexists?"}
    C -- Yes --> D["Load program + tier\nspecific base text"]
    C -- No --> E["Load global fallback\nprograms/global/\nagent_system_prompt_{tier}.txt"]

    A --> F["_load_prompt_sections()\nfrom programs/global/prompt_sections.yaml"]

    D --> G["Assemble system prompt"]
    E --> G
    F --> G

    G --> H["base_text\n+ DOMAIN REFERENCE section\n  (domain_glossary)"]
    H --> I{"document_abbreviations\nprovided?"}
    I -- Yes --> J["+ DOCUMENT-SPECIFIC\nABBREVIATIONS section"]
    I -- No --> K{"bundle_context\nprovided?"}
    J --> K
    K -- Yes --> L["+ BUNDLE SUPPORTING\nDOCUMENTS section"]
    K -- No --> M{"program_context\nprovided?"}
    L --> M
    M -- Yes --> N["+ REGULATORY PROGRAM\nCONTEXT section"]
    M -- No --> O[["Complete system prompt\nReady for LLM"]]
    N --> O
```

### Domain Context Sources

The dynamic sections injected into the system prompt are assembled by `domain_context.py`:

```mermaid
flowchart TD
    A["domain_context.format_glossary(program)"] --> B{"programs/{program}/\nglossary.yaml exists?"}
    B -- Yes --> C["Load program-specific\nglossary terms"]
    B -- No --> D["Load global fallback\nprograms/global/glossary.yaml"]
    C --> E["Format as TERM: definition lines"]
    D --> E

    F["domain_context.format_program_context(program)"] --> G["Load programs/{program}/\nprompt_context.txt"]
    G --> H["Short framing paragraph\n(regulatory framework description)"]

    I["domain_context.format_document_abbreviations(abbreviations)"] --> J["abbreviations dict\nfrom PGVectorStore.\nget_documents_abbreviations()"]
    J --> K["Format as ABBREV: definition lines"]

    E --> L["Injected into\nbuild_agent_system_prompt()"]
    H --> L
    K --> L
```

### Per-Tier Base Prompts

Each quality tier has a distinct base prompt controlling research strategy and tool use:

| Tier | File | Model | Max Turns | Strategy |
|------|------|-------|-----------|----------|
| Deep | `agent_system_prompt_deep.txt` | Sonnet | 15 | Exhaustive multi-turn research, full tool access |
| Analytical | `agent_system_prompt_analytical.txt` | Sonnet | 8 | Efficient targeted research, 3–5 tool calls |
| Focused | `agent_system_prompt_focused.txt` | Haiku | 3 | Brief research, 2–3 tool calls |
| Quick | `agent_system_prompt_quick.txt` | Haiku | 1 | Single search + immediate answer |

Resolution: `programs/{program}/agent_system_prompt_{tier}.txt` → `programs/global/agent_system_prompt_{tier}.txt`

### Runtime Prompt Injections (Agent Loop)

Additional prompts are injected by `AgentService` during the tool-calling loop:

```mermaid
flowchart TD
    A["AgentService.query()"] --> B["build_agent_system_prompt()\nSee above"]
    B --> C["Agent loop begins"]

    C --> D{"Turn limit\napproaching?"}
    D -- "Focused: turn 2\nAnalytical: turn 3" --> E["Inject nudge\nruntime_prompts/nudge.txt\n→ get_nudge_prompt(turns_used, max_turns)"]
    D -- No --> F{"Max turns\nexhausted?"}
    E --> F

    F -- Yes --> G["Inject forced synthesis\nruntime_prompts/forced_synthesis.txt\n→ get_forced_synthesis_instruction()"]
    F -- No --> H{"Claude calls\nfinish_research?"}

    G --> I["Synthesis"]
    H -- Yes --> I

    I --> J{"Synthesis\ncondensing?\n(Analytical, Focused)"}
    J -- Yes --> K["Rebuild as clean\n[system, user] from _all_sources\n+ synthesis_condensed_instruction.txt"]
    J -- No --> L["Use full\nconversation history"]
    K --> M[["Final LLM call\n→ answer"]]
    L --> M

    N["Guardrail check (if enabled)\nguardrail.py on every query"] --> O["runtime_prompts/\nguardrail_system_prompt.txt"]
    O --> P[["Lightweight LLM call\noff-topic? → reject"]]
```

### Runtime Prompt Files

These files live in `query/runtime_prompts/` and are injected by the agent loop — they are structural plumbing, not domain knowledge:

| File | When injected | Purpose |
|------|--------------|---------|
| `nudge.txt` | Turn 2 (Focused) or Turn 3 (Analytical) | Tells the agent to wrap up research and call `finish_research` |
| `forced_synthesis.txt` | When `max_turns` is exhausted | Forces a synthesis answer from gathered evidence |
| `synthesis_condensed_instruction.txt` | Appended to condensed synthesis user message | Guides clean final answer from `_all_sources` |
| `guardrail_system_prompt.txt` | Every query (if guardrail enabled) | Lightweight relevance check before full agent invocation |

### Prompt Section Templates

`query/domain/programs/global/prompt_sections.yaml` defines the wording and structure of the dynamic sections appended to the system prompt. Each entry is a Python `str.format()` template:

| Key | Appended when | Content |
|-----|--------------|---------|
| `domain_reference` | Always | `DOMAIN REFERENCE:` block with glossary terms |
| `document_abbreviations` | `document_abbreviations` is non-empty | `DOCUMENT-SPECIFIC ABBREVIATIONS:` block |
| `bundle_context` | `bundle_context` is provided | `BUNDLE SUPPORTING DOCUMENTS:` block |
| `program_context` | `program_context` is provided | `REGULATORY PROGRAM CONTEXT:` block |
