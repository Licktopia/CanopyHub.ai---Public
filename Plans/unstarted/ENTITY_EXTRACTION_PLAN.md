# Entity Extraction and Indexing — Implementation Plan
## Phase 4, Task 7

---

## Progress

| Step | Description | Status |
|------|-------------|--------|
| 1 | Pydantic schemas (`app/models/schemas.py`) | ✅ Complete |
| 2 | Entity extractor (`app/ingestion/entity_extractor.py`) | ✅ Complete |
| 3 | Entity extractor tests (`tests/test_entity_extractor.py`) | ✅ Complete |
| 4 | Storage layer (`app/db/vector_store.py`) | ✅ Complete |
| 5 | Storage layer tests (`tests/test_vector_store.py`) | ✅ Complete |
| 6 | Config + `.env.example` | ✅ Complete |
| 7 | Ingestion service integration (`app/ingestion/ingestion_service.py`) | ✅ Complete |
| 8 | Ingestion service tests (`tests/test_ingestion_service.py`) | ✅ Complete |
| 9 | App startup wiring (`app/main.py`) | ✅ Complete |
| 10 | Tool definition (`app/query/tools/definitions.py`) | ✅ Complete |
| 11 | Agent service integration (`app/query/agent_service.py`) | ✅ Complete |
| 12 | Agent service tests (`tests/test_agent_service.py`) | ✅ Complete |
| 13 | Migration script (`scripts/extract_entities.py`) | ✅ Complete |
| 14 | BUGS.md + CLAUDE.md / MEMORY.md updates | ✅ Complete |

---

## Goal

Enable exhaustive enumeration queries like "list all facilities in this SIP" or "what Class I areas are analyzed?" that standard RAG retrieval cannot answer reliably. RAG finds the _most relevant_ chunks — it does not guarantee it finds _all_ chunks containing a given entity. The solution is to extract entities at ingestion time, build a per-document index, and expose it via a `list_entities` tool in the agent.

This plan covers all five work areas in dependency order:
1. Data models (Pydantic schemas)
2. Entity extractor module
3. Storage layer
4. Ingestion service integration
5. Agent tool registration

A migration script is also included for re-indexing existing documents.

---

## Taxonomy Overview

Eight entity types are defined in `data/domain/entity_taxonomy.yaml`:

| ID | Name | Open-ended? | Known values? |
|----|------|-------------|---------------|
| `facilities` | Facilities / Emission Sources | Yes | No |
| `class_i_areas` | Class I Areas | No | 156 entries with state + agency |
| `pollutants` | Pollutants | No | 12 entries with aliases |
| `agencies` | Agencies and FLMs | No | Federal + EPA regions + state agencies |
| `source_categories` | Source Categories | No | 20 BART-subject categories |
| `locations` | Geographic Locations | Yes | No |
| `air_quality_regions` | Air Quality Control Regions / RPOs | No | 5 RPOs with member states |
| `regulatory_programs` | Regulatory Programs and Analyses | No | 30+ named programs |

Types with `known_values` can normalize extracted names (e.g., "Guadalupe Mountains NP" → "Guadalupe Mountains National Park"). Open-ended types (`facilities`, `locations`) are stored as extracted.

---

## Architecture

```
PDF
  ↓
PDFParser → ParsedDocument
  ↓
Chunker → list[DocumentChunk]
  ↓
[NEW] EntityExtractor → annotates each chunk with entity_mentions
                      → produces DocumentEntityIndex (aggregated)
  ↓
Embedder → EmbeddedChunks
  ↓
VectorStore.add_chunks()        ← entity_mentions serialized into chunk metadata
VectorStore.store_entity_index() ← entity index stored in document registry
```

At query time, the `list_entities` agent tool reads directly from the entity index in the document registry — no vector search needed.

---

## Step 1 — Pydantic Schemas (`app/models/schemas.py`)

Add four new models. No existing models change — only additions.

### `EntityMention`
Represents a single extracted entity within one chunk.

```python
class EntityMention(BaseModel):
    name: str
    """The entity name as extracted from the text."""

    entity_type: str
    """Matches the id field from entity_taxonomy.yaml (e.g. 'facilities')."""

    normalized_name: str | None = None
    """Canonical name from known_values, if this entity type has a known_values list
    and the extracted name was matched. None for open-ended types."""
```

### `ChunkEntityMentions`
All entities extracted from one chunk. Produced by `EntityExtractor` per chunk.

```python
class ChunkEntityMentions(BaseModel):
    chunk_id: str
    document_id: str
    page_numbers: list[int]
    doc_page_numbers: list[str] | None = None
    mentions: list[EntityMention]
```

### `EntityIndexEntry`
An aggregated entity record across the whole document. One entry per unique (entity_type, normalized_or_raw_name) pair.

```python
class EntityIndexEntry(BaseModel):
    name: str
    """Display name (normalized_name if available, otherwise raw extracted name)."""

    entity_type: str
    mention_count: int
    pages: list[str]
    """Sorted unique doc_page_numbers (or PDF page numbers if doc pages unavailable)."""
```

### `DocumentEntityIndex`
The complete entity index for one document, stored in the document registry.

```python
class DocumentEntityIndex(BaseModel):
    document_id: str
    entities: list[EntityIndexEntry]
    extracted_at: str
    """ISO 8601 timestamp. Used to detect stale indexes after re-ingestion."""
```

### ChunkMetadata update
Add one new optional field to the existing `ChunkMetadata` model:

```python
entity_mentions: dict[str, list[str]] | None = None
"""Per-chunk entity mentions, keyed by entity_type.
   Example: {"facilities": ["AES Hawaii, Inc."], "pollutants": ["SO2", "NOx"]}
   Stored in ChromaDB metadata as a JSON string."""
```

This field is populated by `EntityExtractor` and written into ChromaDB so that retrieval results carry entity context (useful for future query routing in Task 7b).

---

## Step 2 — Entity Extractor (`app/ingestion/entity_extractor.py`)

New module. Follows the same design pattern as the existing `FigureExtractor` (takes a list of chunks, returns annotated chunks).

### Class structure

```python
class EntityExtractor:
    def __init__(self, llm_client: BaseLLM) -> None: ...

    def extract(
        self,
        chunks: list[DocumentChunk],
        on_progress: Callable[[int, int], None] | None = None,
    ) -> tuple[list[DocumentChunk], DocumentEntityIndex]: ...

    def _extract_chunk(self, chunk: DocumentChunk) -> dict[str, list[str]]: ...

    def _normalize(
        self, entity_type: str, raw_name: str
    ) -> str | None: ...

    def _aggregate(
        self,
        document_id: str,
        chunk_results: list[ChunkEntityMentions],
    ) -> DocumentEntityIndex: ...
```

### Taxonomy loading

At module level, load `data/domain/entity_taxonomy.yaml` once (same pattern as `domain_context.py`). Build:
- A dict `ENTITY_TYPES: dict[str, dict]` keyed by `id`
- A normalization lookup `KNOWN_VALUES_LOOKUP: dict[str, dict[str, str]]` — maps `entity_type → {alias_lower: canonical_name}` for all entity types with `known_values`

The normalization lookup is built by iterating `known_values` and indexing every alias (lowercased) and the canonical name itself.

### LLM prompt design

**System prompt** (cached — same for every chunk):
```
You are a named entity extractor for environmental regulatory documents.
Extract entities of these types from the document text provided:

- facilities: Named industrial facilities or emission sources (proper names only)
- class_i_areas: Named Class I areas — national parks, wilderness areas, wildlife refuges
- pollutants: Air pollutants — use standard abbreviations (SO2, NOx, PM2.5, etc.)
- agencies: Government agencies and Federal Land Managers (EPA, NPS, USFS, USFWS, state agencies)
- source_categories: Industrial source categories (e.g. "electric generating units", "cement kilns")
- locations: Geographic locations — states, counties, cities (not Class I areas)
- air_quality_regions: Named RPO study areas or AQCRs (e.g. CENRAP, WRAP, VISTAS)
- regulatory_programs: Named regulatory analyses applied to a facility or area

Known Class I areas include: Hawaii Volcanoes National Park, Haleakala National Park, ...
[full known_values list from taxonomy, injected at startup]

Known pollutant abbreviations: SO2, NOx, PM10, PM2.5, VOC, NH3, CO, Hg, SO4, NO3, EC, OC

Return ONLY valid JSON with exactly these 8 keys. Use empty lists for entity types not found.
Example:
{
  "facilities": ["AES Hawaii, Inc."],
  "class_i_areas": ["Hawaii Volcanoes National Park"],
  "pollutants": ["SO2", "NOx"],
  "agencies": ["Hawaii Department of Health", "EPA Region 9"],
  "source_categories": ["electric generating units"],
  "locations": ["Oahu, Hawaii"],
  "air_quality_regions": ["WRAP"],
  "regulatory_programs": ["BART determination", "Four-Factor Analysis"]
}
```

This system prompt is marked for prompt caching (same `cache_control` pattern used in `llm.py`).

**User message** per chunk:
```
Extract entities from this document excerpt:

---
{chunk.text}
---
```

### Output parsing

Parse the LLM JSON response with `json.loads()`. On `JSONDecodeError` or missing keys, log a warning and return empty dicts for all entity types (don't fail the whole ingestion). Malformed entity values (non-string) are dropped with a debug log.

### Normalization

For each extracted entity value, call `_normalize(entity_type, raw_name)`:
- If `entity_type` has no known_values → return `None` (open-ended)
- Lowercase the raw name, look up in `KNOWN_VALUES_LOOKUP[entity_type]`
- If matched → return the canonical name
- If not matched → return `None` (unknown but valid extraction)

### Aggregation

After all chunks are processed, `_aggregate()` builds `DocumentEntityIndex`:
1. For each `ChunkEntityMentions`, iterate mentions
2. Group by `(entity_type, display_name)` where `display_name = normalized_name or raw name`
3. Accumulate page numbers (use `doc_page_numbers` if available, else `page_numbers`)
4. Count mentions

Sort the final list: first by `entity_type` (alphabetical), then by `mention_count` descending within each type.

### Batching and cost control

Process chunks sequentially. The `ENTITY_EXTRACTION_BATCH_SIZE` config setting controls how many chunks to process before yielding progress. No retry logic — on persistent failure, log and skip (don't block ingestion).

> **Known limitation:** The no-retry stance means a flaky API call during a long ingestion run can silently produce an incomplete entity index with no way to re-run extraction only on the failed chunks short of full re-ingestion. Proper retry logic (exponential backoff, per-chunk error tracking, partial re-extraction) is tracked in `Plans/Unstarted/INGESTION_MONITORING_AND_IMPROVEMENTS.md`.

**Cost estimate (Hawaii SIP, ~800 chunks at Haiku pricing):**
- Input: ~700 tokens/chunk × 800 = ~560K tokens (~$0.14 at $0.25/MTok)
- Output: ~100 tokens/chunk × 800 = ~80K tokens (~$0.10 at $1.25/MTok)
- Prompt caching savings: system prompt ~600 tokens, cached after first call at 10% rate → saves ~$0.04
- **Total: ~$0.20 per full document re-ingestion**

---

## Step 3 — Storage Layer (`app/db/vector_store.py`)

Three additions:

### 3a. Serialize entity_mentions in chunk metadata

In `_metadata_to_chroma()`, add:
```python
"entity_mentions": (
    json.dumps(metadata.entity_mentions) if metadata.entity_mentions else ""
),
```

In `_metadata_from_chroma()` (and `_chroma_to_source_chunk()`), deserialize:
```python
entity_mentions_raw = raw.get("entity_mentions", "")
entity_mentions = json.loads(entity_mentions_raw) if entity_mentions_raw else None
```

### 3b. Store entity index in document registry

`ChromaVectorStore.store_entity_index(index: DocumentEntityIndex) -> None`

Loads the document registry, finds the entry for `index.document_id`, adds or updates an `entity_index` key with `index.model_dump()`, then saves. Raises `KeyError` if the document is not registered (entity index must be stored after `register_document()`).

`ChromaVectorStore.get_entity_index(document_id: str) -> DocumentEntityIndex | None`

Loads registry, returns `DocumentEntityIndex(**entry["entity_index"])` if present, else `None`.

### 3c. Query entity index (serves the agent tool)

`ChromaVectorStore.list_entities(document_id: str | None = None, bundle_id: str | None = None, entity_type: str | None = None) -> list[EntityIndexEntry]`

Determines which documents to query:
- `document_id` → query that document's index only
- `bundle_id` → query all documents in the bundle (bundle registry lookup → list of document_ids)
- Neither → query all registered documents

Loads `DocumentEntityIndex` for each applicable document, merges `EntityIndexEntry` records:
- Same `(entity_type, name)` across documents → sum `mention_count`, union `pages`
- Applies `entity_type` filter if provided

Returns sorted: `entity_type` alpha, then `mention_count` descending.

---

## Step 4 — Ingestion Service Integration (`app/ingestion/ingestion_service.py`)

### Constructor change

Add optional `entity_extractor: EntityExtractor | None = None` parameter. When `None`, entity extraction is skipped (controlled by `settings.entity_extraction_enabled`).

At startup in `app/main.py`, instantiate `EntityExtractor(llm_client)` and pass it to `IngestionService` when `settings.entity_extraction_enabled` is `True`.

### Pipeline insertion

After `chunker.chunk()` returns `all_chunks` and before `embedder.embed_chunks()`:

```python
# Entity extraction (optional — controlled by entity_extraction_enabled setting)
entity_index: DocumentEntityIndex | None = None
if self._entity_extractor is not None:
    on_progress("entity_extraction", "Extracting entities", 0, len(all_chunks))
    all_chunks, entity_index = self._entity_extractor.extract(
        all_chunks,
        on_progress=lambda done, total: on_progress(
            "entity_extraction", "Extracting entities", done, total
        ),
    )
```

After `self._vector_store.add_chunks()` and `self._vector_store.register_document()`:

```python
if entity_index is not None:
    self._vector_store.store_entity_index(entity_index)
    logger.info(
        "Entity index stored: %d unique entities across %d types",
        len(entity_index.entities),
        len({e.entity_type for e in entity_index.entities}),
    )
```

---

## Step 5 — Agent Tool Registration

### 5a. Tool definition (`app/query/tools/definitions.py`)

Add `list_entities` to `TOOL_DEFINITIONS`, inserting before `finish_research` (so `finish_research` remains last and retains its `cache_control` placement):

```python
{
    "type": "function",
    "function": {
        "name": "list_entities",
        "description": (
            "Return all named entities of a given type found in a document or bundle — "
            "e.g. all facilities, all Class I areas, all pollutants. "
            "Use this for exhaustive enumeration queries ('list all facilities', 'what Class I areas '
            "are analyzed?'). Do NOT use query_documents for these — it finds the most relevant "
            "chunks, not all occurrences."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "entity_type": {
                    "type": "string",
                    "enum": [
                        "facilities",
                        "class_i_areas",
                        "pollutants",
                        "agencies",
                        "source_categories",
                        "locations",
                        "air_quality_regions",
                        "regulatory_programs",
                    ],
                    "description": "The category of entities to list.",
                },
                "document_id": {
                    "type": "string",
                    "description": (
                        "Optional. Restrict to a single document. "
                        "Document IDs are provided in the scope context at the top of this session."
                    ),
                },
                "bundle_id": {
                    "type": "string",
                    "description": "Optional. Restrict to all documents in a bundle. Mutually exclusive with document_id.",
                },
            },
            "required": ["entity_type"],
        },
    },
},
```

### 5b. Tool execution (`app/query/agent_service.py`)

In `AgentService._execute_tool()`, add a new branch for `list_entities`:

```python
elif tool_name == "list_entities":
    entity_type = args.get("entity_type")
    document_id = args.get("document_id")
    bundle_id = args.get("bundle_id")

    entries = self._vector_store.list_entities(
        document_id=document_id,
        bundle_id=bundle_id,
        entity_type=entity_type,
    )

    if not entries:
        result = {
            "entities": [],
            "note": (
                "No entity index found. The document may have been ingested before "
                "entity extraction was enabled. Re-ingest to build the index."
            ),
        }
    else:
        result = {
            "entities": [
                {
                    "name": e.name,
                    "pages": e.pages,
                    "mention_count": e.mention_count,
                }
                for e in entries
            ]
        }

    return json.dumps(result)
```

### 5c. AgentService constructor

Add `vector_store: ChromaVectorStore` parameter (it's already passed in, but confirm it's accessible as `self._vector_store` for the new tool execution branch). Review existing constructor — if the vector store is not already stored as an instance attribute, add it.

---

## Step 6 — Configuration (`app/config.py`)

Add two new settings:

```python
# ── Entity Extraction ──────────────────────────────────────────────────────
entity_extraction_enabled: bool = Field(default=True, alias="ENTITY_EXTRACTION_ENABLED")
"""Run entity extraction on ingested chunks to populate the document entity index.
   Adds ~$0.20 per 800-chunk document (Claude Haiku). Disable for fast iteration."""

entity_extraction_batch_size: int = Field(default=50, alias="ENTITY_EXTRACTION_BATCH_SIZE")
"""Number of chunks to process before reporting progress. No effect on output."""
```

Add corresponding entries to `.env.example`.

---

## Step 7 — Tests

### `tests/test_entity_extractor.py` (new file, ~25 tests)

All LLM calls mocked with `unittest.mock.patch`.

| Test | What it verifies |
|------|-----------------|
| `test_extract_returns_annotated_chunks` | `entity_mentions` populated on each chunk |
| `test_extract_facilities_open_ended` | No normalization applied to facilities |
| `test_normalize_class_i_area_canonical` | "Hawaii Volcanoes NP" → "Hawaii Volcanoes National Park" |
| `test_normalize_pollutant_alias` | "sulfur dioxide" → "SO2" |
| `test_normalize_unknown_entity_returns_none` | Unknown name produces `normalized_name=None` |
| `test_aggregate_deduplicates_names` | Same entity in 3 chunks → `mention_count=3` |
| `test_aggregate_merges_pages` | Pages from all mentions, deduplicated and sorted |
| `test_aggregate_sort_order` | Sorted by entity_type asc, mention_count desc within type |
| `test_malformed_llm_json_skips_chunk` | JSONDecodeError → empty mentions, no exception raised |
| `test_missing_key_in_response_skips_type` | Response missing `"facilities"` key → empty list for that type |
| `test_empty_chunk_produces_empty_index` | Zero-chunk input → empty `DocumentEntityIndex` |
| `test_progress_callback_called` | `on_progress` called N times for N chunks |
| `test_extraction_disabled_skips_llm` | When `entity_extractor=None` in service, LLM not called |

### `tests/test_vector_store.py` additions (~6 tests)

| Test | What it verifies |
|------|-----------------|
| `test_store_and_retrieve_entity_index` | Round-trip: store → get returns identical index |
| `test_get_entity_index_missing_returns_none` | Unknown document_id → `None` |
| `test_list_entities_by_type` | Filter by entity_type returns only matching entries |
| `test_list_entities_by_document` | Filter by document_id scopes to that document |
| `test_list_entities_merges_bundle` | Two docs in bundle → entries merged, mention_counts summed |
| `test_entity_mentions_serialized_in_chunk_metadata` | Chunk stored with entity_mentions → retrievable via get_chunks_by_ids |

### `tests/test_ingestion_service.py` additions (~3 tests)

| Test | What it verifies |
|------|-----------------|
| `test_ingest_calls_entity_extractor` | Mock extractor is called during ingest |
| `test_ingest_stores_entity_index` | `store_entity_index` called with aggregated index |
| `test_ingest_skips_extraction_when_disabled` | `entity_extractor=None` → no extraction, no index stored |

### `tests/test_agent_service.py` additions (~4 tests)

| Test | What it verifies |
|------|-----------------|
| `test_list_entities_tool_dispatched` | Agent routes `list_entities` tool call |
| `test_list_entities_returns_formatted_result` | JSON result matches schema |
| `test_list_entities_no_index_returns_note` | Empty index → note about re-ingesting |
| `test_list_entities_tool_definition_present` | `list_entities` present in `TOOL_DEFINITIONS` |

---

## Step 8 — Migration Script (`scripts/extract_entities.py`)

For existing ingested documents that lack an entity index:

```
Usage: uv run python scripts/extract_entities.py [--document-id <id>] [--dry-run]

Flags:
  --document-id   Process only this document (default: all documents without an index)
  --dry-run       Print what would be extracted without writing to disk
```

Logic:
1. Load vector store
2. List all registered documents
3. For each document without an `entity_index` in its registry entry:
   a. Fetch all chunks for the document via `get_chunks_by_ids` (or a new `get_all_chunks_for_document` method)
   b. Reconstruct `DocumentChunk` objects from chunk metadata
   c. Run `EntityExtractor.extract()`
   d. Call `vector_store.store_entity_index()`
4. Print summary: documents processed, entities found per type

---

## Implementation Order

Implement in this sequence to respect dependencies and allow incremental testing:

```
1. app/models/schemas.py          — add 4 new models + ChunkMetadata field
2. app/ingestion/entity_extractor.py  — new module
3. tests/test_entity_extractor.py     — tests for step 2
4. app/db/vector_store.py          — serialize entity_mentions + store/get/list_entities
5. tests/test_vector_store.py      — new tests for step 4
6. app/config.py + .env.example    — new settings
7. app/ingestion/ingestion_service.py — wire EntityExtractor into pipeline
8. tests/test_ingestion_service.py — new tests for step 7
9. app/main.py                     — instantiate EntityExtractor at startup
10. app/query/tools/definitions.py  — add list_entities tool definition
11. app/query/agent_service.py      — add _execute_tool branch for list_entities
12. tests/test_agent_service.py     — new tests for steps 10-11
13. scripts/extract_entities.py    — migration script
14. BUGS.md                        — no new bugs expected; update if any found
15. CLAUDE.md / MEMORY.md          — update current phase and task status
```

---

## Design Decisions and Trade-offs

### Single LLM call extracts all 8 entity types at once
Rather than one call per entity type (8 × N chunks = 8× API calls), a single call per chunk extracts all types simultaneously. The system prompt lists all types with brief descriptions. This is ~30% larger per call but reduces API calls by 8×.

### Extraction at ingestion time, not query time
The project plan specifies ingestion-time extraction. The alternative (extract on first `list_entities` query) would avoid API costs for documents never queried for entities, but adds unpredictable latency to the first query. Ingestion-time extraction keeps query paths fast and predictable.

### Entity index lives in the document registry (JSON), not ChromaDB
The entity index is a document-level aggregate — querying it doesn't need vector search. Storing it alongside the existing document registry JSON is simpler and faster to query than adding a new ChromaDB collection.

### `entity_mentions` on chunks is optional infrastructure
Tagging individual chunks with their extracted entities (stored in ChromaDB metadata) enables future query routing: "bias retrieval toward chunks tagged with entity X." This is not implemented in this task but the data is captured cheaply here. If it turns out to add noise or cost, it can be stripped from `_metadata_to_chroma()` without changing the index.

### No re-extraction on update
If a document's text is changed (re-upload), the ingestion service will produce a new entity index. The old index is overwritten in the registry (keyed by `document_id`). There is no diff or merge logic.

### Normalization is best-effort
For open-ended types (`facilities`, `locations`), no normalization is applied — names are stored as extracted. For types with `known_values`, normalization is a simple alias-to-canonical lookup. Fuzzy matching (e.g., "AES Hawaii" matching "AES Hawaii, Inc.") is not implemented in this task — the lawyer should add aliases to the taxonomy if near-duplicates appear in the entity index.
