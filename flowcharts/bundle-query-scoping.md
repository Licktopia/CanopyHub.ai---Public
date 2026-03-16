# Bundle Query Scoping

How documents are grouped into bundles and how query scope is resolved
at retrieval time. Implemented across `shared/db/vector_store.py` and
`query/retriever.py`.

## Bundle model

A **bundle** is a named container for a set of related documents that together
form one logical filing (e.g. "Hawaii 2024 Regional Haze SIP").

```
Bundle
├── program             ← ProgramType enum: regional_haze | naaqs
│                           routes per-program glossary, entity taxonomy,
│                           agent system prompts, and figure/table extraction
├── master document     ← one per bundle; its TOC and abbreviations apply to all
├── appendix document
├── appendix document
└── supporting document
```

Rules:
- Every bundle has exactly **one** master document
- Every bundle has exactly **one** program (`regional_haze` or `naaqs`)
- A document belongs to at most **one** bundle at a time
- Standalone documents (`bundle_id = NULL`) are fully queryable on their own
- `bundle_id` is stored on every **chunk row** — bundle-scoped vector search
  filters at the DB level with no join required

## Scoping Flow Chart

```mermaid
flowchart TD
    A["Query arrives\nAgentRequest or QueryRequest"] --> B{"Scope provided?"}

    B -->|document_id set| C["Single document scope\nFilter: WHERE document_id = X\nApplied in both pgvector query\nand FTS search"]

    B -->|bundle_id set| D["Bundle scope\nvector_store.get_bundle_document_ids\nreturns list of all doc IDs in bundle"]
    D --> D2["Filter: WHERE document_id IN list\nApplied in both searches\nAbbreviations come from\nmaster document only"]

    B -->|document_ids list| E["Explicit subset scope\nFilter: WHERE document_id IN list\nUsed for multi-doc selections\nin the frontend scope picker"]

    B -->|None| F["All documents scope\nNo filter applied\nSearches entire corpus"]

    C & D2 & E & F --> G["HybridRetriever.retrieve\nvector search + FTS search\nboth receive same doc_ids filter"]

    G --> H["RRF merge + rerank\nResults ranked by relevance\nwithin the scoped set"]
```

## Bundle Assignment Flow Chart

```mermaid
flowchart TD
    U["User drags document\nonto bundle in ingestion UI"] --> API["PUT /api/documents/{id}/bundle\nAssignDocumentRequest\ndocument_id + bundle_id + bundle_role + role"]

    API --> CHECK{"bundle_role == master\nAND bundle already\nhas a master?"}
    CHECK -->|Yes| ERR["409 Conflict\n'Bundle already has a master document'"]
    CHECK -->|No| ASSIGN["vector_store.assign_document_to_bundle\nUpdates documents table:\n— bundle_id\n— bundle_role\n— role label\nUpdates all chunk rows:\n— bundle_id column"]

    ASSIGN --> RESULT["DocumentRecord returned\nDocument now scoped to bundle\nNo re-embedding needed"]
```

## Abbreviation scoping

When a query is bundle-scoped, abbreviations (e.g. `BART`, `RPG`, `FLM`) come
**exclusively from the master document's** parsed abbreviation list — never from
appendices. This prevents conflicting definitions from different authors in the
same filing.

Source: `query/agent_service.py` — `get_document_abbreviations` tool checks
`bundle_role == "master"` when bundle context is active.

## Relevant files

| File | Role |
|------|------|
| `shared/db/vector_store.py` | `get_bundle_document_ids()`, `assign_document_to_bundle()`, `query()`, `fts_search()` |
| `query/retriever.py` | Scope resolution logic (`HybridRetriever.retrieve`) |
| `ingestion/api/bundles_api.py` | Bundle CRUD endpoints |
| `ingestion/api/documents_api.py` | `PUT /{id}/bundle`, `DELETE /{id}/bundle` |
| `shared/models/schemas.py` | `BundleRecord`, `BundleRole`, `DocumentRecord` |
| `shared/db/schema.sql` | `bundles` table, `bundle_id` FK on `chunks` |
