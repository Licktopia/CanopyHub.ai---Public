# SIP Document Analyzer — Project Plan

## Overview

A RAG-powered tool that enables environmental lawyers to upload and query State Implementation Plan (SIP) documents — particularly Regional Haze SIPs — and related EPA documents (proposals, final rules, final actions, and response to comments documents). The tool returns precise answers with exact citations (page numbers, section references, quoted source text) so attorneys can quickly find relevant factual information, digest what's in a document, identify regulatory requirements, and locate relevant passages without reading hundreds of pages manually.

**Document scope:** SIPs (particularly Regional Haze SIPs), EPA proposals to act on state SIPs, EPA final rules and final actions on SIPs, and EPA response to comments (RTC) documents. While the architecture could be adapted to other areas of environmental law in the future, this project is specifically tailored to SIP documents.

### Primary Use Case: Document Digestion and Information Extraction

The lawyer works to protect clean air and deals almost exclusively with SIP documents. These documents are often hundreds of pages long, and the lawyer needs to quickly understand what they say about specific topics, facilities, and analyses. The tool's primary job is to help the lawyer **digest document content efficiently** — surfacing the relevant factual information so the lawyer can then apply their own legal expertise to develop arguments.

The lawyer does the legal reasoning. The tool does the reading.

Example real-world queries:
- "Did the facility owner and/or the state agency do a Four-Factor Analysis of potential emission reduction measures for [specific facility]?"
- "Did those Four-Factor Analyses show or determine that any of the analyzed emission reduction measures would be reasonable based on the four reasonable progress factors?"
- "What does this document say about visibility impairment at [specific Class I area]?"
- "What emission limits does this SIP propose for [specific facility] and for which pollutants?"
- "How does EPA characterize the state's reasonable progress goals in this proposal?"
- "What comments did EPA receive on [specific topic] and how did EPA respond in the RTC?"

### Key Requirements

- **Precision over creativity**: Answers must be grounded in the source document. No hallucination.
- **Exact citations**: Every assertion in the tool's response must reference specific page numbers and quote the source text, so the lawyer can verify.
- **Factual information extraction**: The tool should accurately report what the document says about a given topic — the lawyer will handle the legal analysis and argument development themselves.
- **Regulatory awareness**: Understanding of environmental law terminology (BART, reasonable progress, Class I areas, visibility impairment, Four-Factor Analysis, SIP requirements, etc.)
- **Document structure preservation**: Must handle tables, footnotes, cross-references, section hierarchies.

---

## Tech Stack

| Component | Technology | Status |
|-----------|-----------|--------|
| Backend | Python 3.11+ + FastAPI | ✅ Microservices: query (port 8000) + ingestion (port 8001) + Celery worker |
| Frontend | React + TypeScript + Vite + Tailwind CSS 4 | ✅ Two apps: query frontend (5173) + ingestion frontend (5174); query frontend is mobile-responsive |
| Document Processing | PyMuPDF (fitz) + pdfplumber + openpyxl | ✅ PDF: tables via pdfplumber, figures via vision pipeline, LLM-powered TOC/abbreviation extraction; Excel: two-tier heuristic + Claude layout detection |
| Vision Pipeline | Claude Haiku (via LiteLLM) | ✅ Figure descriptions + complex table extraction at ingestion time |
| Embeddings | `voyage-law-2` via Voyage AI API | ✅ Legal-specific, 16K context, asymmetric (document vs query input type) |
| Reranker | Voyage `rerank-2.5` | ✅ Cross-encoder reranking, broad fetch → narrow rerank pattern |
| Vector Database | PostgreSQL + pgvector | ✅ Alembic migrations; cosine HNSW index; `chunks`, `documents`, `bundles` tables |
| LLM | Claude via LiteLLM | ✅ Haiku for tools/extraction; Sonnet for main answers |
| LLM Abstraction | LiteLLM | ✅ Swap Claude/GPT/Gemini by changing `MODEL_HEAVY`/`MODEL_LIGHT` env vars |
| Search | Hybrid: semantic (pgvector) + keyword (PostgreSQL FTS) | ✅ RRF merge (k=60), optional rerank layer |
| Task Queue | Celery + Redis | ✅ Background ingestion jobs; job_id polling via `/api/documents/jobs/{job_id}` |
| Auth | JWT Bearer tokens | ✅ Password-gated; `POST /api/token`; all endpoints protected |
| Migrations | Alembic | ✅ `alembic upgrade head` applied at service startup |
| Deployment | Docker (3 containers) + AWS ECS | ✅ `Dockerfile.query`, `Dockerfile.ingestion`, `Dockerfile.worker` |
| Entity Extraction | Claude Haiku (batched, 5-min TTL cache) | ✅ 12 entity types; stored in document registry; agent `list_entities` tool |
| Cost Tracking | Custom tracker → JSONL + CloudWatch | ✅ Per-call token/cost logging; optional UI display |

### Key Python Packages

```
fastapi
uvicorn
anthropic
voyageai                          # Legal-specific embeddings (voyage-law-2) + reranking (rerank-2.5)
litellm                           # LLM provider abstraction — unified interface for Claude, OpenAI, Gemini, etc.
PyMuPDF (fitz)
pdfplumber
openpyxl                          # Excel (.xlsx) parsing for spreadsheet ingestion
python-multipart
pydantic
psycopg2-binary
pgvector
alembic
celery[redis]
python-jose[cryptography]
mcp                               # MCP server SDK (future)
```

---

## Architecture

```
┌──────────────────────────┐  ┌──────────────────────────────┐
│   Query Frontend          │  │   Ingestion Frontend          │
│   (React, port 5173)      │  │   (React, port 5174)          │
│  ┌───────┐ ┌──────────┐  │  │  ┌──────────┐ ┌───────────┐  │
│  │ Chat  │ │ Sources  │  │  │  │  Upload  │ │  Bundles  │  │
│  │ Query │ │ PDF View │  │  │  │  Library │ │  Manager  │  │
│  └───────┘ └──────────┘  │  │  └──────────┘ └───────────┘  │
└──────────┬───────────────┘  └─────────────┬────────────────┘
           │ REST API (JWT)                   │ REST API (JWT)
           ▼                                  ▼
┌─────────────────────────┐  ┌──────────────────────────────────────────┐
│   Query Service          │  │   Ingestion Service (port 8001)           │
│   (FastAPI, port 8000)   │  │                                          │
│                         │  │   POST /api/documents/upload (→ job_id)   │
│  POST /api/query         │  │   GET  /api/documents/jobs/{id}          │
│  POST /api/agent         │  │   GET/DELETE /api/documents              │
│                         │  │   POST/GET/PATCH /api/bundles             │
│  1. Embed query          │  │         │                                │
│  2. pgvector + FTS       │  │         ▼                                │
│  3. RRF merge            │  │   ┌──────────────────────────────────┐   │
│  4. Rerank (Voyage)      │  │   │  Celery Worker (Redis queue)     │   │
│  5. Build prompt         │  │   │  1. Parse (PDF or Excel)         │   │
│  6. Claude via LiteLLM   │  │   │  2. Section-aware chunking       │   │
│  7. Return cited answer  │  │   │  3. Figure extraction (vision)   │   │
│                         │  │   │  4. Entity extraction (Haiku)    │   │
│  Agent mode:            │  │   │  5. Embed (voyage-law-2)         │   │
│  tool-calling loop       │  │   │  6. Store → PostgreSQL+pgvector  │   │
│  (6 tools, max 20 turns) │  │   │  7. Register doc + entity index  │   │
└─────────────────────────┘  └──────────────────────────────────────────┘
           │                               │
           └───────────┬───────────────────┘
                       ▼
         ┌───────────────────────────────────────┐
         │  shared/                              │
         │  ┌──────────────┐  ┌───────────────┐  │
         │  │  PGVectorStore│  │  PostgreSQL   │  │
         │  │  PostgreSQL   │  │  FTS (tsvector│  │
         │  │  + pgvector   │  │  + GIN index) │  │
         │  └──────────────┘  └───────────────┘  │
         │  ┌──────────────┐  ┌───────────────┐  │
         │  │  VoyageEmbedder│ │  CostTracker  │  │
         │  │  (voyage-law-2)│ │  (JSONL +     │  │
         │  └──────────────┘  │  CloudWatch)  │  │
         │                    └───────────────┘  │
         └───────────────────────────────────────┘
```

---

## Document Bundle Model

SIP filings are not single documents. A state's Regional Haze SIP submission typically consists of a main document plus multiple appendices, sometimes delivered as separate PDFs. Related EPA actions (proposal, final rule, RTC) are filed separately but belong to the same legal proceeding. The bundle model groups related documents so they can be queried together as a unit.

### Data Model

**Bundle** — the logical filing package:
```
bundle_id: UUID
title: str             # e.g., "Hawaii 2024 Regional Haze SIP"
created_at: datetime
master_document_id: UUID
```

**Document** — a single ingested file (PDF or Excel) with an optional pointer to its bundle:
```
document_id: UUID
bundle_id: UUID | None    # None = standalone / unassigned
role: str | None          # Free text: "main", "Appendix C — Traffic Analysis", "supporting", etc.
```

**Chunk** (PostgreSQL `chunks` table) — includes `bundle_id` column so bundle-scoped searches can filter at the database level without a two-step lookup.

### Query Scoping

| Scope | How |
|-------|-----|
| Single document | `document_id=X` |
| Entire bundle (primary use case) | `bundle_id=Y` |
| Explicit subset of documents | `document_ids=[X, Y, Z]` |

### Design Notes

- **Appendices as physical PDFs vs. embedded**: Sometimes all appendices are in one PDF; sometimes each is a separate file. The bundle model handles both — a document's `role` describes its logical place in the filing regardless of physical delivery.
- **Supporting documents**: Non-appendix documents belonging to the same filing (technical memos, reference documents) are assigned to the bundle with an appropriate `role` label.
- **Standalone documents**: A document can exist without a bundle (`bundle_id=None`) — useful before a bundle has been assigned.
- **Subset queries**: When querying across a specific set of documents (e.g., documents mentioned in the conversation), pass an explicit `document_ids` list rather than relying on a bundle.
- **`role` is free text**: Labels like `"Appendix C — Traffic Analysis"` are more useful in citations than an opaque enum. Filtering *by* role is not a primary use case.

### Storage

Bundles are stored in a `bundles` PostgreSQL table (`bundle_id`, `title`, `master_document_id`, `created_at`). The `bundle_id` is stored in each chunk row in the `chunks` table so bundle-scoped filtering happens at the database level (no two-step lookup). Documents carry `bundle_id` and `bundle_role` columns in the `documents` table.

---

## Active Backlog

### Quality/Cost Tiers ✅ Complete

User-controlled quality/cost tiers reduce per-query costs by letting lawyers trade thoroughness for speed. All tiers route through `/api/agent` — the tier controls parameters, not the endpoint.

| | **Deep** | **Analytical** | **Focused** (default) | **Quick** |
|---|---|---|---|---|
| System prompt | `agent_system_prompt_deep.txt` | `agent_system_prompt_analytical.txt` | `agent_system_prompt_focused.txt` | `agent_system_prompt_quick.txt` |
| Synthesis model | Sonnet | Sonnet | Haiku | Haiku |
| Max turns | 15 | 8 | 3 | 1 |
| Default excerpts per tool call | 10 | 5 | 8 | 10 |
| top_k_rerank | 15 | 12 | 10 | 10 |
| History condensing | No | After turn 3 | No | N/A |
| Synthesis condensing | No | Yes | Yes | No |
| Finish nudge | No | At turn 4 | At turn 2 | N/A |
| Conversation history | Yes | Yes | Yes | No |
| Est. cost/query | ~$0.20–0.35 | ~$0.08–0.15 | ~$0.03–0.06 | ~$0.01–0.03 |

**Implemented optimisations:**
- **Synthesis condensing** (Analytical, Focused): rebuilds synthesis as clean `[system, user]` from `_all_sources` — strips Haiku planning text, dedup notices, entity/section results (~35% fewer input tokens)
- **History condensing** (Analytical): replaces older tool results with compact one-line-per-excerpt summaries after turn 3, reducing Haiku input tokens on later turns
- **Finish nudge** (Analytical at turn 3, Focused at turn 2): injects "consider finishing" message to push agent toward `finish_research`
- **Per-tier agent system prompts**: each tier gets its own prompt file with tailored research strategy, efficiency rules, and tool guidance — no shared placeholders
- **Quick tier**: skips conversation history, suppresses max-turns warning, uses Haiku for synthesis
- **Focused tier**: 3 turns with Haiku synthesis, conversation history for follow-ups, affordable middle ground

**Key files:** `query/tier_config.py` (TierConfig dataclass), `query/prompts/agent_system_prompt_{deep,analytical,focused,quick}.txt`, `query/frontend/src/components/query/TierSelector.tsx`

**Remaining cost investigation work:**
- Developer cost dashboard (fed from `usage.jsonl`, per-query breakdown by tier/turn/model) — not yet built



### Evaluation Harness

`query/eval/evaluator.py` and `data/eval/test_cases.yaml` exist, but the scoring pipeline is incomplete and needs more test cases. Full evaluation workflow:

- **Test case format**: Each case in `test_cases.yaml` contains a query, the expected document(s), and expected page numbers (not chunk IDs — page numbers are stable across re-chunking)
- **Retrospective annotation**: Run queries, review retrieved chunks and answers, grade them. More tractable than hunting through 300-page documents upfront for expected chunks
- **Annotation CLI** (`scripts/annotate_eval.py` — not yet built):
  - Loads queries from `test_cases.yaml`
  - Runs each query, displays retrieved chunks + LLM answer
  - Prompts lawyer to grade each chunk (relevant/not relevant) and the answer (correct/partial/wrong)
  - Saves grades back to `test_cases.yaml` as ground truth for future regression runs
- **LLM-as-Judge**: Use Claude to score retrieval quality (faithfulness, context relevance, answer relevance) without ground truth annotation — good for catching quality degradation after pipeline changes
- **Separate concerns**: narrow query eval (`/api/query`) and agent eval (`/api/agent`) are different problems; start with narrow query eval, agent eval requires LLM-as-Judge rather than ground truth annotation

### Retrieval Rank Tuning

`RETRIEVAL_RANK_LOG_ENABLED=true` appends a record to `data/logs/retrieval_rank.jsonl` for every query, logging which rank each cited chunk appeared at before and after reranking. Each record now includes `quality_tier` so analysis can be segmented by tier (each tier has different `default_n_results` and `top_k_rerank`). Process:

1. Enable the flag and run 20–30 representative queries across all four tiers
2. Analyze which retrieval ranks actually get cited in final answers, segmented by tier
3. Use this to tune `TOP_K_RETRIEVAL`, `TOP_K_RERANK`, and the RRF `k` constant per tier
4. Document findings — the right values depend on document characteristics (length, structure density)

---

## Domain Reference

This section documents the domain knowledge encoded into the system and how it is distributed. Maintained collaboratively with the lawyer.

### How Regulatory Awareness Is Distributed

Domain expertise is encoded across five layers — no fine-tuning or model training required:

| Layer | What It Handles | Where |
|-------|----------------|-------|
| **System Prompt** | Claude's role, SIP expertise, information extraction approach | `query/prompts/system_prompt.txt` |
| **Domain Glossary** | Universal regulatory concepts (BART, Four-Factor, RPG, etc.) injected into every prompt; document-specific abbreviations extracted from each document's own acronyms section and injected separately | `query/domain/glossary.yaml` + per-document abbreviations via `query/domain_context.py` |
| **Query Templates** | Structured extraction patterns for common SIP analysis tasks | `query/domain/templates.yaml`, `query/templates.py` |
| **Entity Taxonomy** | 12 named entity types extracted at ingestion; powers `list_entities` tool | `ingestion/domain/entity_taxonomy.yaml` |
| **Chunking Hints** | Section-header patterns for recognizing SIP document structure | `ingestion/domain/sip_structure.yaml` |

The key insight: **you don't train or fine-tune a model for domain awareness**. You encode domain expertise into the prompt layer through collaboration with the lawyer. This is cheaper, faster to iterate, and easier to maintain than any model training approach. Claude already has substantial environmental law knowledge from training — the prompt layer activates and focuses it.

### System Prompt Design

The system prompt (`query/prompts/system_prompt.txt`) establishes Claude's role and enforces citation behavior. Core structure:

```
You are a legal research assistant specializing in Clean Air Act compliance and
State Implementation Plans (SIPs), particularly Regional Haze SIPs. You have
particular expertise in:
- Regional Haze Rule requirements (40 CFR 51.308-309)
- BART determinations and the four statutory factors
- Four-Factor Analysis of emission reduction measures for reasonable progress
- Reasonable progress goals and long-term visibility strategies
- State Implementation Plans (SIPs) and EPA approval/disapproval processes
- EPA proposals, final rules, final actions, and response to comments documents
- Federal Land Manager consultation requirements
- Visibility impairment analysis at Class I areas

You are helping an environmental attorney digest and extract information from
SIP documents and related EPA actions. Your job is to accurately report what
the document says so the attorney can apply their own legal expertise.

RULES:
1. ONLY use information from the provided document excerpts. Report what the
   document says — do not add your own legal analysis or conclusions.
2. EVERY assertion must cite the specific page number(s) and quote the relevant text.
3. If the document excerpts don't contain enough information to answer, say so
   explicitly — never speculate or fill gaps with outside knowledge.
4. Use the format: [Page X] "quoted text" for all citations.
5. Be thorough — if multiple sections of the document address the query, report
   all of them, not just the first match.
6. If the document appears to be missing information that would normally be expected
   (e.g., a Four-Factor Analysis that doesn't address one of the four factors),
   note what appears to be absent from the excerpts provided.
7. Use precise regulatory terminology as it appears in the document.
```

### Domain Glossary vs. Document Abbreviations

Two separate vocabulary layers are injected into every prompt:

1. **Global glossary** (`query/domain/glossary.yaml`) — regulatory concepts that apply universally across all SIP documents. These are definitional and conceptual: BART, Four-Factor Analysis, Class I Area, RPG, URP, etc. Loaded once at startup, injected into every system prompt. Maintained with the lawyer — expand based on what queries reveal as gaps.

2. **Document abbreviations** — extracted from each document's own abbreviations/acronyms section at parse time and stored in the registry. These are document-specific: state agency names, facility codes, local program names. Retrieved at query time from the documents in scope and injected as a separate `DOCUMENT-SPECIFIC ABBREVIATIONS:` block in the system prompt.

The two layers are complementary. The glossary covers regulatory boilerplate Claude needs to interpret domain jargon. Document abbreviations cover state- or document-specific usage the glossary can't anticipate.

**Current glossary terms** (`query/domain/glossary.yaml`):
```
BART = Best Available Retrofit Technology — required under Section 169A of the Clean Air Act
  for major sources that may cause or contribute to visibility impairment at Class I areas.
  The four statutory BART factors are: (1) cost of compliance, (2) energy and non-air quality
  environmental impacts, (3) existing pollution control technology in use, (4) remaining useful life.

Four-Factor Analysis = An analysis of potential emission reduction measures evaluated
  against the four "reasonable progress" factors under 40 CFR 51.308(f)(2): (1) cost of
  compliance, (2) time necessary for compliance, (3) energy and non-air quality environmental
  impacts of compliance, (4) remaining useful life of the source.

Class I Area = National parks and wilderness areas given special visibility protection under the
  Clean Air Act (e.g., Grand Canyon, Shenandoah). Federal Land Managers (FLMs) have an
  affirmative responsibility to protect air quality related values (AQRVs) in these areas.

RPG = Reasonable Progress Goal — the visibility improvement target a state commits to for
  each Class I area in a given planning period.

URP = Uniform Rate of Progress — the "glide path" from current visibility conditions to
  natural conditions by 2064, used as a benchmark for evaluating reasonable progress.

RTC = Response to Comments — the document in which EPA responds to public comments received
  on a proposed rule. Often published alongside or as part of the final rule.
```

### Query Templates

Pre-built structured extraction patterns in `query/domain/templates.yaml`. These are **information extraction templates**, not argument generators. Exposed in the UI for quick access. Free-form queries are equally important — templates are shortcuts, not constraints.

```
Four-Factor Analysis Summary:
  "For {facility}, extract from the document:
   1. Was a Four-Factor Analysis of potential emission reduction measures conducted?
      If so, by whom (facility owner, state agency, or both)?
   2. What emission reduction measures were analyzed?
   3. For each measure, what did the analysis determine regarding the four
      reasonable progress factors (cost of compliance, time necessary for
      compliance, energy and non-air quality environmental impacts, remaining
      useful life)?
   4. Which measures, if any, were determined to be reasonable and necessary
      to make reasonable progress?
   5. What emission limits or controls were ultimately proposed or required?
   Cite the exact page and passage for each finding."

BART Determination Summary:
  "For the BART determination for {facility}, extract from the document:
   1. Which pollutants are addressed?
   2. What is discussed regarding each of the four statutory BART factors
      (cost of compliance, energy and non-air quality environmental impacts,
      existing pollution control technology, remaining useful life)?
   3. What control technologies were considered?
   4. What emission limits are proposed?
   5. What is the cost-effectiveness analysis ($/ton)?
   Cite the exact page and passage for each finding."

Reasonable Progress Summary:
  "For the reasonable progress analysis, extract from the document:
   1. What reasonable progress goals (RPGs) are established for each Class I area?
   2. How do the RPGs compare to the Uniform Rate of Progress (URP)?
   3. What sources were evaluated for additional controls?
   4. Were Federal Land Manager (FLM) comments addressed? If so, how?
   5. If RPGs fall below the URP, what justification does the state provide?
   Cite the exact page and passage for each finding."

EPA Proposal Summary:
  "For this EPA proposal/final action, extract:
   1. What is EPA proposing to approve or disapprove, and why?
   2. What are EPA's key findings or determinations?
   3. What specific elements of the state's SIP does EPA address?
   4. What conditions or requirements does EPA impose, if any?
   Cite the exact page and passage for each finding."

Response to Comments Summary:
  "For the response to comments on {topic}:
   1. What comments were received on this topic?
   2. How did EPA respond to each comment?
   3. Did EPA make any changes based on the comments?
   Cite the exact page and passage for each finding."
```

### Entity Taxonomy

SIP documents contain a rich set of named entities. Extracting and indexing these at ingestion time enables exhaustive enumeration queries (e.g., "list all Class I areas affected by this SIP") via the agent's `list_entities` tool. Canonical definition lives in `ingestion/domain/entity_taxonomy.yaml`.

**Refine with the lawyer** — they know which entity types appear in practice and which matter most.

| Entity Type | Description | Examples |
|---|---|---|
| **Facilities / Emission Sources** | Named industrial facilities subject to analysis or regulation | Huntington Power Equip LLC, AES Shady Point, Muskogee Power Plant Unit 4 |
| **Class I Areas** | Designated wilderness areas, national parks given special visibility protection | Caney Creek Wilderness, Upper Buffalo Wilderness, Guadalupe Mountains NP |
| **Geographic Locations** | States, counties, cities — where sources are located and where receptors are affected | Arkansas, Sebastian County, Shreveport Louisiana |
| **Air Quality Regions** | Air quality control regions (AQCRs) and airsheds | Central States Air Quality Study region |
| **Pollutants** | Named air pollutants and their abbreviations | SO₂, NOx, PM₁₀, PM₂.₅, VOC, ammonia |
| **Agencies** | Regulatory agencies and Federal Land Managers | EPA Region 6, ADEQ, U.S. Forest Service, National Park Service |
| **Regulatory Programs** | Named programs, analyses, or requirements applied to facilities | BART, Four-Factor Analysis, Reasonable Progress, Long-Term Strategy |
| **Source Categories** | Industry/equipment types used in grouping sources | Electric generating units (EGUs), industrial boilers, cement kilns |
| **Visibility Metrics** | Quantitative visibility measures | deciviews, light extinction, baseline conditions |
| **Implementation Periods** | Planning periods and milestone years | 2018–2028 planning period, 2064 goal year |
| **Monitoring Networks** | Air quality monitoring infrastructure | IMPROVE network, CASTNET |
| **Control Technologies** | Emission control equipment and approaches | SCR, SNCR, fabric filter, low-NOx burners |

**How entity metadata is used:**
- **Document-level index**: aggregated roster of all entities found across all chunks — enables direct lookup without vector search
- **Chunk-level tags**: each chunk carries the entities found within it — enables retrieval pre-filtering to chunks that mention a specific facility or Class I area
- **Agent tool**: `list_entities(entity_type, document_id, bundle_id)` lets the agent enumerate entities before making targeted `query_documents` calls

---

## MCP Server Integration

**Goal:** Expose the document analysis system as an MCP (Model Context Protocol) server, so it can be used as a tool inside Claude Desktop, Claude Code, or any MCP-compatible AI client.

### Why This Matters

MCP is Anthropic's open standard for connecting AI models to external tools and data. By wrapping the tool as an MCP server, the environmental lawyer can query their documents directly from Claude Desktop — no need to switch to a separate web app. This also positions the tool as a plugin that works inside any MCP-compatible client.

### How MCP Works

- An **MCP server** exposes **tools** (functions the AI can call) and **resources** (data the AI can read)
- An **MCP client** (Claude Desktop, Claude Code, custom apps) discovers available tools and calls them
- Communication happens over stdio (local) or HTTP with SSE (remote/cloud)
- The protocol handles tool discovery, parameter schemas, and response formatting

### MCP Tool Interface

```
Tool: query_documents
  - Input: { query: string, document_id?: string, bundle_id?: string }
  - Output: { answer: string, citations: [...] }

Tool: list_documents
  - Input: {}
  - Output: { documents: [{ id, name, page_count, upload_date }] }

Tool: get_document_sections
  - Input: { document_id: string }
  - Output: { sections: [{ title, page_range }] }

Tool: list_entities
  - Input: { document_id?: string, entity_type?: string }
  - Output: { entities: [{ name, entity_type, mention_count, pages }] }

Tool: upload_document
  - Input: { file_path: string, document_name?: string }
  - Output: { document_id: string, job_id: string }
```

These tools reuse existing service logic — MCP is an interface layer, not a rewrite. The existing `query/` and `ingestion/` modules are called directly; `app/mcp/server.py` is the thin wrapper.

### Implementation Tasks

1. **Implement the MCP server** (`app/mcp/server.py`):
   - Use the official `mcp` Python SDK
   - Register tools with proper JSON schemas
   - Wire each handler to call existing query/ingestion modules
   - Handle streaming responses for long answers
2. **Local testing with Claude Desktop**:
   - Configure Claude Desktop to connect via stdio transport
   - Test full workflow: Claude Desktop → MCP server → RAG pipeline → cited answer
   - Verify tool discovery, parameter validation, error handling
3. **Remote MCP server** (cloud deployment):
   - Adapt from stdio (local) to HTTP+SSE (remote)
   - Add authentication layer for the remote endpoint
   - Deploy alongside existing ECS infrastructure
4. **MCP resources** (optional):
   - Expose document metadata as MCP resources (not just tools)
   - Lets the AI client browse available documents before querying

### Example User Experience

```
Lawyer (in Claude Desktop): "I uploaded the Oklahoma Regional Haze SIP last week.
What arguments does the state make for their BART determination for Unit 5 at
the Muskogee power plant?"

Claude Desktop automatically:
1. Calls list_documents → finds the Oklahoma SIP
2. Calls list_entities with entity_type="facilities" → confirms "Muskogee Power Plant Unit 5"
3. Calls query_documents with a targeted question
4. Returns a detailed answer with page citations from the SIP
```

---

## Future Work

### Staging / Production Environment Split

Support continuous development by having a stable staging environment where new features can be tested before promoting to production.

The main constraint is that re-ingesting documents in each environment is expensive. Two viable approaches:

- **DB snapshot promotion** — take a point-in-time snapshot of the prod DB and restore it into staging when needed. Staging is fully isolated but starts from real data; no re-embedding required.
- **Small representative corpus** — maintain one or two small documents permanently ingested in staging for day-to-day feature development. Full real-data testing done against prod snapshots as needed.

The migration risk (staging schema changes affecting prod) means pointing staging at a live prod DB replica is not recommended.

*Not actively being worked on.*

---

### Ingestion UI Overhaul ✅ Complete

The ingestion UI is the org admin's primary tool for managing the document library.

**Completed (March 2026):**
- **Multi-file upload queue** — drag-and-drop or browse, up to 5 concurrent uploads, per-file progress bars
- **Persistent job state** — close the page and return; all in-flight and completed jobs are visible via Celery AsyncResult polling
- **Filter and search** — combo selector + free-text search filtering by state, document type, date, and name
- **Bundle management** — drag-and-drop document assignment to bundles; working group picker for assigning documents to bundles inline
- **Ingestion quality signals** — 8 per-document signals (missing TOC, low table extraction, short chunks, low section coverage, no vision chunks, vision errors, no entities, low entity density) surfaced as inline amber ⚠ badges; per-signal and "dismiss all" dismissal with notes stored in `quality_notes` jsonb column

**Who uses it:** Org admins manage their private document library here. The shared public library (see Tenancy below) is managed separately by the platform operator.

---

### Lawyer Feedback Loop ✅ Complete

The query UI needed a lightweight mechanism for the lawyer to flag answers that were wrong or unhelpful, so quality issues could be identified and addressed.

**Completed (March 2026):**
- **BLUF prompt** — query UI shows the most recent answer at the top in a compact "bottom line up front" summary format before the detailed response
- **Thumbs up/down** — per-answer feedback button pair in the query frontend; records `positive` / `negative` sentiment
- **Flag answer** — separate flag button for marking a response as seriously wrong or misleading; recorded as `flagged` type
- **`POST /api/feedback`** — query service endpoint that stores feedback in a PostgreSQL `feedback` table (query, answer, sentiment, document/bundle scope, timestamp)
- **`ENABLE_FEEDBACK` env var** — feature flag to disable the feedback UI and endpoint if not needed
- Feedback data is stored for future offline analysis (answer quality trends, common failure modes)

---

### Tenancy and Multi-User Accounts

**Two-tier document library model:**

- **Shared public library** — public regulatory filings (SIPs, EPA proposals, final rules, RTCs) ingested once by the platform operator and available to all tenants. No point in each org re-ingesting the same public documents. This reduces ingestion cost dramatically and improves over time for everyone.
- **Private org library** — documents uploaded by an org (internal memos, draft comments, expert reports, client materials). Isolated per tenant; never visible to other orgs.

Query scope spans both: users can query against public documents, their own private documents, or both together. Access control ensures a cross-library query never returns another org's private documents.

**Account model:**
- Start with single-user accounts but design the data model to support multiple users per org with an admin role from the beginning — adding multi-user later should not be a retrofit
- Customers include law firms, NPOs, advocacy groups, government agencies — not just law firms
- Org admins manage their private library via the ingestion UI; the public library is managed by the platform operator

**Key data model implications:**
- `tenant_id` on all private documents and chunks
- Public documents have no `tenant_id` (or a reserved sentinel value)
- Query-time access control: scope = public + requesting tenant's private docs
- Auth0 or AWS Cognito replaces the current shared-password JWT scheme (see Infrastructure Scaling)

*Not actively being worked on. Design the tenancy boundary correctly before building any other multi-user features.*

---

### Conversation History Persistence

Currently conversation history is client-side only — lost on page refresh. For a professional research tool users expect to return to previous sessions.

**Scope:** Per-user history. Each user sees their own past conversations.

**What persists:**
- The full message thread (queries, answers, tool steps)
- The document/bundle scope that was active
- Timestamps

**Notes:**
- Requires a `conversations` table in PostgreSQL
- Ties into the tenancy work — once multi-user accounts land, `user_id` is the natural partition key
- Should include a simple conversation list/sidebar so users can navigate back to past sessions

*Not actively being worked on.*

---

### Export / Report Generation

Users need to take research out of the tool and into their workflow — lawyers live in Word, not web apps.

**Target outputs:** PDF and Word (.docx), both offered as download options.

**What gets exported:**
- The answer with full citations formatted cleanly
- Source excerpts with page references
- Optionally the full conversation if it was a multi-turn session

**Notes:**
- The export should look professional — not a raw dump of the UI. Formatted headings, numbered citations, document references.
- Python has good libraries for both formats (`reportlab`/`weasyprint` for PDF, `python-docx` for Word)

*Not actively being worked on.*

---

### Query Guardrails

Two lightweight layers to keep queries focused and on-topic:

1. **Input classifier** — a single Haiku call before any retrieval runs. Simple prompt: "Is this query related to environmental law, regulatory filings, or SIP documents?" If no, reject immediately with a friendly message. Cost is negligible and no Sonnet or retrieval work is wasted.

2. **Retrieval confidence check** — after pgvector search, if all top similarity scores are below a threshold the query is likely off-topic or unanswerable from the current documents. Short-circuit before the LLM call with a "I couldn't find relevant content in the documents for this query" response.

The thin-context case (on-topic query, insufficient retrieved evidence) is already handled — the system prompt explicitly instructs Claude to say it lacks sufficient information rather than speculate.

*Not actively being worked on.*

---

## Infrastructure Scaling

These items were intentionally deferred — the current architecture is sufficient at current scale. Revisit when document volume or user load makes them necessary.

- **S3 document storage**: Replace the EFS upload volume with an S3 bucket. EFS is more expensive, harder to manage, and doesn't support pre-signed URLs for direct browser downloads. S3 is the natural fit for blob storage at scale.
- **Auth0 or AWS Cognito**: Replace the shared-password JWT scheme with a proper identity provider when multi-user or multi-tenant access is needed. The current single-password approach is intentional for the single-lawyer use case; this is the upgrade path when that changes.

---

## Project Structure

```
sip-document-analyzer/
├── CLAUDE.md                    # Claude Code project context (conventions, current state)
├── PROJECT_PLAN.md              # This file
├── BUGS.md                      # Bug tracking log (BUG-NNN entries)
├── pyproject.toml               # Python project metadata + dependencies
├── alembic.ini                  # Alembic configuration
├── .env.example                 # Environment variable template
│
├── shared/                      # Shared code imported by both services
│   ├── config.py                # Pydantic Settings singleton (all env vars)
│   ├── auth.py                  # JWT validation helpers
│   ├── logging_config.py        # Structured logging setup
│   ├── models/
│   │   └── schemas.py           # All Pydantic models (480+ lines)
│   ├── db/
│   │   ├── vector_store.py      # PGVectorStore (PostgreSQL + pgvector + FTS)
│   │   └── schema.sql           # PostgreSQL DDL (reference)
│   ├── embedder/
│   │   └── embedder.py          # BaseEmbedder + VoyageEmbedder (voyage-law-2)
│   └── cost/
│       ├── tracker.py           # Per-call token/cost logging (JSONL + CloudWatch)
│       └── stats.py             # Cost aggregation & reporting
│
├── query/                       # Query service (FastAPI, port 8000)
│   ├── main.py                  # App entry point + lifespan
│   ├── llm.py                   # LiteLLM wrapper (BaseLLM, LiteLLMClient, chat())
│   ├── retriever.py             # HybridRetriever: pgvector + FTS + RRF + rerank
│   ├── reranker.py              # BaseReranker + VoyageReranker
│   ├── query_service.py         # Query orchestration (retrieve → prompt → LLM)
│   ├── agent_service.py         # Agentic query loop (tool-calling, tier-aware)
│   ├── tier_config.py           # Quality/cost tier definitions (Deep/Analytical/Focused/Quick)
│   ├── domain_context.py        # Glossary & abbreviations for prompt injection
│   ├── templates.py             # Pre-built extraction templates
│   ├── prompts.py               # Prompt building, chunk formatting, tier prompt loading
│   ├── api/
│   │   ├── queries_api.py       # POST /api/query (+ ?stream=true SSE)
│   │   ├── agent_api.py         # POST /api/agent (+ ?stream=true SSE)
│   │   └── auth_api.py          # POST /api/token
│   ├── tools/
│   │   ├── definitions.py       # Claude tool schema definitions
│   │   └── implementations.py   # Tool implementation functions
│   ├── domain/
│   │   ├── glossary.yaml        # Environmental law term definitions
│   │   └── templates.yaml       # Query template definitions
│   ├── prompts/
│   │   ├── system_prompt.txt                # Base system prompt (lawyer-editable)
│   │   ├── agent_system_prompt_deep.txt         # Agent prompt: exhaustive research
│   │   ├── agent_system_prompt_analytical.txt   # Agent prompt: thorough research (Sonnet)
│   │   ├── agent_system_prompt_focused.txt      # Agent prompt: brief multi-turn (Haiku)
│   │   ├── agent_system_prompt_quick.txt        # Agent prompt: single search + answer
│   │   ├── prompt_sections.yaml             # Reusable prompt components
│   │   ├── nudge.txt                        # Finish-research nudge
│   │   ├── forced_synthesis.txt             # Forced synthesis instruction
│   │   └── synthesis_condensed_instruction.txt  # Condensed synthesis instruction
│   ├── eval/
│   │   ├── evaluator.py         # Evaluation harness
│   │   └── retrieval_rank_log.py # Rank logging for retrieval eval
│   ├── scripts/                 # Developer CLI utilities
│   └── frontend/                # Query React app (port 5173)
│
├── ingestion/                   # Ingestion service (FastAPI, port 8001)
│   ├── main.py                  # App entry point + lifespan
│   ├── celery_app.py            # Celery configuration (Redis broker)
│   ├── tasks.py                 # Celery task: ingest_document_task
│   ├── pdf_parser.py            # PDF parsing (PyMuPDF + pdfplumber)
│   ├── chunker.py               # Section-aware chunking (~600 tokens + 100 overlap)
│   ├── figure_extractor.py      # Vision pipeline (Claude) for figures/complex tables
│   ├── entity_extractor.py      # Named entity extraction & indexing (12 types)
│   ├── ingestion_service.py     # Orchestration: parse→chunk→extract→embed→store
│   ├── api/
│   │   ├── documents_api.py     # POST/GET/DELETE /api/documents, job polling
│   │   ├── bundles_api.py       # POST/GET/PATCH /api/bundles
│   │   └── auth_api.py          # POST /api/token
│   ├── domain/
│   │   ├── entity_taxonomy.yaml # Entity type definitions (12 types, extraction prompts)
│   │   └── sip_structure.yaml   # SIP document structure patterns for parsing
│   ├── scripts/
│   │   └── extract_entities.py  # Backfill entity extraction for existing docs
│   └── frontend/                # Ingestion React app (port 5174)
│
├── alembic/                     # PostgreSQL schema migrations
│   ├── env.py
│   └── versions/
│       └── 20260308_*.py        # Initial schema (chunks, documents, bundles tables)
│
├── data/
│   ├── documents/               # Uploaded PDFs
│   ├── eval/
│   │   └── test_cases.yaml      # Evaluation test cases (YAML, lawyer-maintainable)
│   └── logs/
│       ├── usage.jsonl          # LLM cost tracking log
│       └── retrieval_rank.jsonl  # Retrieval ranking evaluation log
│
├── tests/                       # pytest test suite (714+ tests)
│   ├── conftest.py
│   ├── test_pdf_parser.py       # 27+ tests
│   ├── test_chunker.py          # 27+ tests
│   ├── test_embedder.py         # 8+ tests (mocked)
│   ├── test_vector_store.py     # 28+ tests
│   ├── test_ingestion_service.py # 27+ tests
│   ├── test_entity_extractor.py # 21+ tests
│   ├── test_figure_extractor.py # 31+ tests
│   ├── test_llm.py              # 29+ tests
│   ├── test_retriever.py        # 16+ tests
│   ├── test_reranker.py         # 15+ tests
│   ├── test_query_service.py    # 13+ tests
│   ├── test_agent_service.py    # 50+ tests (all mocked)
│   ├── test_prompts.py          # 9+ tests
│   ├── test_domain_context.py   # 6+ tests
│   ├── test_templates.py        # 10+ tests
│   ├── test_tool_definitions.py # 9+ tests
│   ├── test_tool_implementations.py # 25+ tests
│   ├── test_api_endpoints.py    # 27+ tests
│   ├── test_cost_tracker.py     # 20+ tests
│   ├── test_auth.py             # 7+ tests
│   ├── test_bundle_service.py   # 20+ tests
│   ├── test_evaluator.py        # 20+ tests
│   └── test_stats.py            # 14+ tests
│
├── Dockerfile.query             # Query service container
├── Dockerfile.ingestion         # Ingestion service container
├── Dockerfile.worker            # Celery worker container
├── docker-compose.yml           # Production
├── docker-compose.dev.yml       # Local development
└── docker-compose.gpu.yml       # GPU-enabled (RTX 4090)
```

---

## Environment Variables

```env
# API Keys
ANTHROPIC_API_KEY=sk-ant-...
VOYAGE_API_KEY=pa-...

# Database & Queue
DATABASE_URL=postgresql://user:pass@localhost:5432/sipdb
REDIS_URL=redis://localhost:6379/0

# Auth
APP_PASSWORD=your-password-here                    # Single shared password for JWT issuance
SECRET_KEY=your-secret-key-here                    # JWT signing secret
# PROTECTED_BUNDLE_IDS=uuid1,uuid2                 # Optional: specific bundles requiring auth

# LLM model selection — LiteLLM format: "anthropic/claude-sonnet-4-6", "openai/gpt-4o", etc.
MODEL_HEAVY=anthropic/claude-sonnet-4-6            # Main RAG answers — accuracy-critical
MODEL_LIGHT=anthropic/claude-haiku-4-5-20251001    # Tools, entity extraction, figure descriptions

VOYAGE_EMBEDDING_MODEL=voyage-law-2
VOYAGE_RERANK_MODEL=rerank-2.5

# Reranker
RERANKER_ENABLED=true
RERANKER_PROVIDER=voyage

# Retrieval tuning
CHUNK_SIZE=600
CHUNK_OVERLAP=100
TOP_K_RETRIEVAL=50                                 # Broad fetch from each source before RRF
TOP_K_RERANK=15                                    # After cross-encoder reranking

# Agent
AGENT_MAX_TURNS=20

# Entity extraction
ENTITY_EXTRACTION_ENABLED=true
ENTITY_EXTRACTION_BATCH_SIZE=10

# Cost tracking
SHOW_COST=true
SHOW_COST_IN_UI=false
COST_LOG_PATH=data/logs/usage.jsonl
# COST_CLOUDWATCH_LOG_GROUP=sip-analyzer/costs    # Optional: CloudWatch sink

# Retrieval evaluation logging
RETRIEVAL_RANK_LOG_ENABLED=false
RETRIEVAL_RANK_LOG_PATH=data/logs/retrieval_rank.jsonl

# Storage paths
UPLOAD_DIR=./data/documents

# Sentry (optional)
# SENTRY_DSN=https://...
```

---

## Embedding Model Strategy

The embedding model is the most impactful component in a RAG system — it determines whether the right chunks are retrieved.

### Active Model: voyage-law-2
- **Why**: Purpose-built for legal retrieval, trained on massive legal corpora, 16K token context, outperforms general-purpose models by ~6% on legal benchmarks
- **Asymmetric embedding**: `input_type="document"` for chunks at ingestion, `input_type="query"` at query time
- **How**: Via `voyageai` Python SDK; controlled by `VOYAGE_EMBEDDING_MODEL` env var

### Reranker: voyage rerank-2.5
- **Why**: Cross-encoders examine query-document pairs together for deeper relevance scoring; ~35% reduction in hallucinations, particularly impactful for legal documents
- **Pattern**: Retrieve 50 chunks broadly from each source → RRF merge → reranker scores → top 15 → return top N to Claude
- **How**: Voyage API call after initial retrieval; controlled by `VOYAGE_RERANK_MODEL` env var

---

## LLM Model Strategy

The LLM layer uses LiteLLM as a provider-agnostic abstraction. Models can be changed by config, not code.

### Model Tiers

Not every task requires the most capable model. Two tiers keep costs down without sacrificing accuracy where it matters:

| Tier | Env Var | Default | Used For |
|------|---------|---------|----------|
| Heavy | `MODEL_HEAVY` | `anthropic/claude-sonnet-4-6` | Main RAG answer generation — citation-critical, legal accuracy |
| Light | `MODEL_LIGHT` | `anthropic/claude-haiku-4-5-20251001` | Entity extraction, figure description, tool calls |

Haiku is ~20x cheaper than Sonnet. Using it for lightweight tasks significantly reduces cost at scale without affecting answer quality.

### Provider Switching via LiteLLM

LiteLLM provides a single unified interface over 100+ models. Changing provider is a config change, not a code change:

```
MODEL_HEAVY=anthropic/claude-sonnet-4-6   # Anthropic (default)
MODEL_HEAVY=openai/gpt-4o                 # OpenAI
MODEL_HEAVY=gemini/gemini-2.0-flash       # Google
```

### Important Caveat

Switching providers is not purely mechanical. Different models respond differently to the same prompt — especially for structured tasks like citation formatting and instruction following. **Always re-run the evaluation suite after swapping models** to verify output quality has not degraded. The abstraction makes swapping *possible*; the evaluation framework makes it *safe*.

### LLM Models Worth Testing

| Model | Provider | Notes |
|-------|----------|-------|
| `claude-sonnet-4-6` | Anthropic | Default heavy model — strong instruction following, good citation formatting |
| `claude-haiku-4-5-20251001` | Anthropic | Default light model — fast, cheap, good for tool/extraction tasks |
| `gpt-4o` | OpenAI | Strong baseline comparison for main answer generation |
| `gemini-2.0-flash` | Google | Fast and cheap, good light-task alternative |
