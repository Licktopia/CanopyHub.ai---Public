# CLAUDE.md — SIP Document Analyzer

## Project Overview

This is a RAG-powered document analysis tool for environmental lawyers who work with State Implementation Plans (SIPs), particularly Regional Haze SIPs. It allows users to upload SIP documents and related EPA documents (proposals, final rules, final actions, response to comments) and query them with natural language. The tool returns precise answers with exact citations (page numbers, quoted source text).

**Primary use case: Document digestion and information extraction.** The lawyer needs to quickly understand what a 300-page SIP or EPA action says about specific facilities, analyses, and requirements. The tool helps the lawyer digest document content efficiently — surfacing relevant factual information with citations so the lawyer can then apply their own legal expertise to develop arguments. The lawyer does the legal reasoning; the tool does the reading.

**Document scope:** SIPs (particularly Regional Haze SIPs), EPA proposals to act on state SIPs, EPA final rules and final actions, and EPA response to comments (RTC) documents. The architecture could be adapted for other environmental law document types in the future, but this project is specifically tailored to SIP documents.

**See `PROJECT_PLAN.md` for the full detailed plan, architecture, and phased implementation guide.**

**See `BUGS.md` for a log of bugs found during development, their root causes, and the fixes applied.**

## Tech Stack

- **Backend**: Python 3.11+, FastAPI
- **Frontend**: React with TypeScript
- **PDF Processing**: PyMuPDF (fitz) + pdfplumber
- **Embeddings**: `voyage-law-2` via Voyage AI API — legal-specific, 16K context, tops legal retrieval benchmarks
- **Reranker**: Voyage `rerank-2.5` — cross-encoder reranking for precision
- **Vector DB**: PostgreSQL + pgvector
- **LLM**: Claude via LiteLLM (provider-agnostic abstraction) — Haiku for lightweight tasks, Sonnet for main answer generation; swap to OpenAI/Gemini/etc. by changing a config string
- **Search**: Hybrid — semantic (vector similarity) + keyword (BM25 via rank_bm25)

## Bug Tracking

Whenever a bug is found and fixed during development, add an entry to `BUGS.md` before closing out the task. Each entry must include:

- **BUG-NNN** — sequential ID (increment from the last entry in the file)
- **Status** — Fixed / Open / Investigating
- **Discovered** — when/where it was found
- **Symptom** — what the user or developer actually observed
- **Root cause** — the technical explanation of why it happened
- **Fix** — what was changed and in which files, including any trade-offs

Add the entry even for bugs that were minor or self-evident — the log is most useful when it's complete. If a bug is discovered but not yet fixed, add it with `Status: Open`.

## Code Conventions

- Use Python type hints everywhere
- Pydantic models for all data structures and API schemas
- Async FastAPI endpoints
- Docstrings on all public functions explaining what they do AND why
- Environment variables for all configuration (never hardcode API keys)
- Use `logging` module, not print statements

## Project Structure

```
app/
├── main.py              # FastAPI app entry
├── config.py            # Pydantic Settings
├── ingestion/           # PDF parsing, chunking, embedding, storage
├── query/               # Retrieval, Claude integration, prompts
├── eval/                # Evaluation framework
├── api/                 # API route handlers
└── models/              # Pydantic schemas
frontend/                # React app
data/                    # PDFs and ChromaDB persistence
tests/                   # pytest tests
```

## Critical Design Decisions

### Chunking Strategy
- Section-aware chunking that respects document structure (don't split mid-section)
- Target: ~500-800 tokens per chunk with ~100 token overlap
- Tables are kept as complete units
- Every chunk carries metadata: page_number(s), section_title, document_id, chunk_id

### Citation Requirements
- This is for lawyers — accuracy is non-negotiable
- Every answer must reference specific page numbers
- Source text must be quoted so the lawyer can verify
- If the retrieved context is insufficient, say so rather than guessing

### Domain Awareness (Regulatory Knowledge)
- **We do NOT fine-tune or train models** for environmental law knowledge
- Instead, domain expertise is encoded across four layers:
  1. **System Prompt** (`app/query/prompts.py`) — Claude's role as a SIP document research assistant, focused on accurate information extraction (not argument generation)
  2. **Domain Glossary** (`app/query/domain_context.py`, data in `data/domain/glossary.yaml`) — definitions of BART, Four-Factor Analysis, RPG, FLM, Class I areas, EPA proposals/final rules, RTC, etc., injected into prompts
  3. **Query Templates** (`app/query/templates.py`) — pre-built information extraction templates (Four-Factor Analysis Summary, BART Determination Summary, Facility Overview, EPA Proposal Summary, etc.)
  4. **Chunking hints** (`data/domain/sip_structure.yaml`) — patterns for recognizing SIP document structure during parsing
- Claude already has substantial environmental law knowledge from training — the prompt layer activates and focuses it
- **Key principle: the tool extracts information, the lawyer does the legal reasoning**
- The lawyer is the key collaborator for building and refining domain content
- See `PROJECT_PLAN.md` Phase 2 for full details and examples

### Retrieval
- Hybrid search: combine vector similarity with BM25 keyword search
- Legal documents use specific terms of art — keyword search catches these when semantic search might miss
- Use Reciprocal Rank Fusion to merge results from both methods
- Phase 4 adds a reranker step: retrieve broadly (top 20-50), then rerank to select top 3-5 for Claude

### Embedding Model Strategy
- **The embedder is a swappable interface** — abstract base class with concrete implementations
- Active: `VoyageEmbedder` using `voyage-law-2` API (legal-specific, superior for legal docs)
- Controlled by `EMBEDDING_PROVIDER` env var (default: "voyage")
- See `PROJECT_PLAN.md` "Embedding Model Strategy" section for details

### Document Bundle Model
A **bundle** is a named group of related PDFs that together constitute a single logical filing. SIP submissions routinely consist of a main document plus 20+ appendices, each delivered as a separate PDF. EPA actions (proposals, final rules, RTCs) are related documents from the same proceeding. Bundles let the lawyer query all of these together as a unit.

**Key concepts:**
- **Bundle** — a named container (`bundle_id`, `title`, `created_at`)
- **Master document** — one document per bundle is designated master; it holds the single table of contents (which may reference the other PDFs as appendices) and the single glossary of abbreviations that applies to the whole filing. All other documents in the bundle inherit abbreviations from the master.
- **Role** — free-text label describing a document's place in the filing (e.g., `"main"`, `"Appendix A — Emissions Inventory"`, `"EPA Proposal"`, `"supporting"`). Not an enum — lawyers choose their own descriptive labels.
- **Standalone documents** — a document with no bundle assignment (`bundle_id=None`) remains fully queryable on its own.

**Query scoping (three levels):**
| Scope | How |
|-------|-----|
| Single document | `document_id=X` |
| Entire bundle | `bundle_id=Y` |
| All documents / cross-bundle | no filter |

**Storage:**
- `bundle_registry.json` alongside `document_registry.json` — tracks bundle metadata
- `bundle_id` stored in every chunk's ChromaDB metadata — bundle-scoped vector search filters at the DB level (no two-step lookup)
- Abbreviations for a bundle query come exclusively from the master document's glossary

**Design rules:**
- Every bundle must have exactly one master document
- A document belongs to at most one bundle at a time
- The table of contents lives only in the master document; appendices may or may not be listed there
- The master document's abbreviations section applies to all documents in the bundle
- See `PROJECT_PLAN.md` "Document Bundle Model" section for the full data model

## Environment Setup

```bash
# Install dependencies (uv manages the .venv automatically)
uv sync

# Copy and configure environment
cp .env.example .env
# Edit .env with your ANTHROPIC_API_KEY

# Run the backend
uv run uvicorn app.main:app --reload --port 8000

# Run tests
uv run pytest
```

## Current Phase

**Phase 4 in progress** — Core pipeline complete (ingestion, hybrid retrieval, reranking, agentic query loop, React frontend, entity extraction). Current focus: remaining Phase 4 items (eval harness).

### Phase 4 Progress
- [x] Task 2: Reranking layer (`app/query/reranker.py`)
- [x] Task 3: Agentic Query Brain (`app/query/agent_service.py`)
- [x] Task 7: Entity Extraction and Indexing — **COMPLETE**
  - `app/ingestion/entity_extractor.py` — per-chunk LLM extraction, 5-min prompt cache
  - `app/db/vector_store.py` — `store_entity_index`, `get_entity_index`, `list_entities`
  - `app/query/tools/definitions.py` — `list_entities` tool exposed to agent
  - `app/query/agent_service.py` — `_tool_list_entities` implementation
  - `scripts/extract_entities.py` — migration script for pre-existing documents
  - `data/domain/entity_taxonomy.yaml` — 12 entity types (8 original + 4 added by lawyer)
  - Config: `ENTITY_EXTRACTION_ENABLED`, `ENTITY_EXTRACTION_BATCH_SIZE`
  - 714 tests passing
- [x] voyage-law-2 embeddings (`VoyageEmbedder`) — **COMPLETE**
  - `app/ingestion/embedder.py` — `VoyageEmbedder` replacing `VoyageLawEmbedder` stub
  - `voyageai` added to `pyproject.toml`; `EMBEDDING_PROVIDER=voyage` is now the default
  - Asymmetric embedding: `input_type="document"` for chunks, `input_type="query"` for queries
  - 8 unit tests in `TestVoyageEmbedder` (mocked client — no real API calls); 712 tests passing

## Current Tasks

### Backlog
- [ ] Phase 4: Evaluation harness (test cases, scoring)
- [ ] Phase 4: Figure extraction improvement (vision pipeline for figure content)
- [ ] Phase 5: Cloud Deployment — containerize, split into 3 services (ingestion, query, embedding), split frontend into query app + separate ingestion app (see PROJECT_PLAN.md Phase 5)
- [ ] Phase 6: MCP Server Integration (Claude Desktop, Claude Code integration)

## Key Files to Understand

When starting work on this project:
1. `PROJECT_PLAN.md` — Full architecture and implementation details
2. `app/config.py` — All configuration settings
3. `app/ingestion/pdf_parser.py` — How PDFs are processed
4. `app/ingestion/chunker.py` — How text is split into retrievable chunks
5. `app/query/prompts.py` — System prompts that enforce citation behavior and domain expertise
6. `app/query/domain_context.py` — Environmental law glossary injected into prompts
7. `app/query/templates.py` — Specialized analysis templates (BART review, reasonable progress, etc.)
8. `app/query/retriever.py` — The hybrid search pipeline
9. `data/domain/glossary.yaml` — Environmental law term definitions (maintained with lawyer input)
10. `data/domain/entity_taxonomy.yaml` — Named entity types (facilities, Class I areas, pollutants, agencies, etc.) with extraction prompts and known values; used for ingestion-time entity indexing (Phase 4+)
11. `app/ingestion/entity_extractor.py` — Ingestion-time entity extraction; builds per-document EntityIndex stored in registry
12. `app/mcp/server.py` — (Phase 6) MCP server exposing tools for Claude Desktop integration

## Testing

**Policy: write tests immediately after each module, before moving on.**
Tests are not an afterthought — they are the verification step that closes out each build task.

### When to test
- After `pdf_parser.py` → test with a real SIP PDF: verify page numbers, section headers, table extraction
- After `chunker.py` → verify chunk boundaries, token counts, metadata, no mid-sentence splits
- After `embedder.py` → verify embedding shape, batch processing, API response handling
- After the repository layer → verify store/retrieve roundtrip
- After each API endpoint → verify request/response contracts

### Test file locations
Each module in `app/` has a corresponding test file in `tests/`:
- `tests/test_pdf_parser.py`
- `tests/test_chunker.py`
- `tests/test_embedder.py`
- `tests/test_vector_store.py`
- `tests/test_ingestion_service.py`
- `tests/test_integration.py` — end-to-end: upload PDF → query → verify citations

### Running tests
```bash
# Run all tests
uv run pytest

# Run a specific file
uv run pytest tests/test_pdf_parser.py -v
```

### What makes a good test here
- Use real SIP document PDFs (place samples in `data/documents/`) — synthetic data won't catch real parsing failures
- Assert on specifics: exact page numbers, section titles, chunk counts — not just "it didn't crash"
- For the ingestion pipeline, the most important invariant is: **every chunk must have accurate page_numbers in its metadata**, because the entire citation system depends on it

## Common Tasks

- **Add a new document**: `POST /api/documents/upload` with multipart form data
- **Query a document**: `POST /api/query` with `{ "document_id": "...", "query": "..." }`
- **Run evaluation**: `python -m app.eval.evaluator`
- **Run MCP server locally** (Phase 6): `python -m app.mcp.server` (connects via stdio for Claude Desktop)

## Service Layer Architecture

The project follows strict separation of concerns. Each layer has a single responsibility and must not reach into another layer's domain.

```
┌─────────────────────────────────────────────────────────────┐
│  Interface Layer  app/api/  app/mcp/                        │
│  Thin entry points only — no business logic here            │
├─────────────────────────────────────────────────────────────┤
│  Service Layer    app/ingestion/  app/query/                 │
│  All business logic and orchestration lives here            │
├─────────────────────────────────────────────────────────────┤
│  Repository Layer  app/db/                                   │
│  All database/vector store access — ChromaDB, BM25          │
├─────────────────────────────────────────────────────────────┤
│  Helpers  app/utils/                                         │
│  Pure, stateless utility functions — no side effects        │
├─────────────────────────────────────────────────────────────┤
│  Models  app/models/                                         │
│  Pydantic schemas only — no logic                           │
└─────────────────────────────────────────────────────────────┘
```

**Rules to enforce:**
- **Interface layer** (`app/api/`, `app/mcp/`): Route/tool handlers call service functions and return responses. If a handler has more than ~10 lines of logic, that logic belongs in the service layer. No FastAPI `Request`/`Response` objects outside this layer.
- **Service layer** (`app/ingestion/`, `app/query/`): Orchestrates between repositories, external APIs, and other services. No raw database calls — always go through the repository layer.
- **Repository layer** (`app/db/`): All ChromaDB, BM25, and future vector store interactions are encapsulated here. Services never call ChromaDB directly.
- **Helpers** (`app/utils/`): Pure functions only — text processing, token counting, format conversion. No state, no I/O, no dependencies on services or repositories.
- **Models** (`app/models/`): Pydantic schemas for data structures and API contracts. No methods that perform business logic.

## Future Productization Notes

The current system is single-tenant by design. Keep the following in mind to avoid making a future multi-tenant SaaS pivot harder:

- **Don't hardcode collection names or registry paths** in ways that assume a single user — each tenant will eventually need isolated document storage
- **The `collection_name` param on `ChromaVectorStore` is the right pattern** — it was added for test isolation but is exactly the hook needed for per-tenant isolation later; preserve and extend this pattern rather than working around it

## Architecture Notes

The project is structured so that core logic lives in `app/ingestion/` and `app/query/`, and interface layers (FastAPI REST API, MCP server) are thin wrappers that call into that shared logic. This means:
- `app/api/` — REST API interface (for React frontend and direct API consumers)
- `app/mcp/` — MCP interface (for Claude Desktop, Claude Code, and MCP-compatible clients)
- Both call the same underlying ingestion, retrieval, and query modules
- New interfaces can be added without duplicating business logic

## Git Conventions

**Never push directly to `main`.** main has branch protection enabled — all changes must go through a pull request. Always create a branch, commit there, and open a PR.

### Branch Naming

Format: `type/short-description` (lowercase, hyphen-separated)

| Type | When to use |
|------|-------------|
| `feat` | New feature or capability |
| `fix` | Bug fix |
| `refactor` | Code restructuring with no behavior change |
| `test` | Adding or updating tests |
| `chore` | Maintenance, config, dependencies |
| `docs` | Documentation only |
| `perf` | Performance improvement |

Examples:
```
feat/prompt-caching-cost-control
fix/vision-api-rate-limit
refactor/bm25-hybrid-merge
test/figure-extractor-coverage
chore/update-litellm-dependency
```

### Commit Messages

Format: **Conventional Commits** — `type(scope): short imperative description`

**Valid scopes** for this project:
- `ingestion` — PDF parsing, chunking, embedding, figure/table extraction
- `query` — retrieval, LLM calls, agent, prompts, tools
- `api` — FastAPI route handlers
- `mcp` — MCP server
- `config` — app configuration and environment variables
- `db` — ChromaDB, BM25, vector store layer
- `eval` — evaluation harness
- `cost` — cost tracking
- `frontend` — React app
- `tests` — test infrastructure (use specific scope when possible)

Examples:
```
feat(query): add prompt caching with TTL-based cost control
fix(ingestion): reduce vision API rate limit errors during figure extraction
refactor(db): simplify BM25 hybrid rank fusion logic
test(query): add token usage assertions to LLM service tests
chore(config): add CACHE_TTL and COST_LOG_PATH env vars
perf(ingestion): batch figure extraction requests to stay under rate limit
```

Rules:
- Description is lowercase, imperative mood ("add", not "adds" or "added")
- No period at the end
- 72 characters max for the subject line
- Body is optional — use for non-obvious "why", not "what"

### Version Bumping

**Every PR must bump the version in `pyproject.toml`.** A GitHub Actions check (`version-check.yml`) blocks merging if the version is unchanged.

Use [semver](https://semver.org/) conventions:
- `patch` (0.2.x) — bug fixes, docs, chores, minor tweaks
- `minor` (0.x.0) — new features, non-breaking enhancements
- `major` (x.0.0) — breaking changes, major architectural shifts

Edit the `version` field in `pyproject.toml` as part of the branch before opening the PR.

### Pull Requests

When pushing a branch and opening a PR, use this template (already in `.github/PULL_REQUEST_TEMPLATE.md`):

```markdown
## Summary
- Bullet point summary of what changed and why

## Changes
- List key files/modules modified

## Testing
- How the change was verified (tests run, manual testing, etc.)
```
