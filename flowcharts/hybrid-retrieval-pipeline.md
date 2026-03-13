# Hybrid Retrieval Pipeline

How a natural language query becomes a ranked list of source chunks.
Implemented in `query/retriever.py: HybridRetriever.retrieve()`.

## Flow Chart

```mermaid
flowchart TD
    A["retrieve(query, n_results, scope)"] --> B{"Scope?"}

    B -->|document_id| C["Single document filter"]
    B -->|bundle_id| D["vector_store.get_bundle_document_ids\nResolve to list of doc IDs"]
    B -->|document_ids| E["Explicit doc ID list"]
    B -->|None| F["No filter — all documents"]

    C & D & E & F --> G["Determine fetch width\nreranker present?\n→ broad_n = top_k_retrieval (50)\n→ fetch_n = broad_n × 2 (100)\nno reranker:\n→ fetch_n = n_results × 2"]

    G --> H["embed_query\nVoyage API: voyage-law-2\ninput_type='query'\nasymmetric embedding"]

    H --> PA["Vector search\nvector_store.query\npgvector cosine similarity\nreturns 100 chunks"]
    H --> PB["FTS search\nvector_store.fts_search\nPostgreSQL ts_rank_cd\ntsvector GIN index\nreturns 100 chunks"]

    PA --> RRF["Reciprocal Rank Fusion\nscore = Σ 1 / (k=60 + rank)\nChunks in both lists get\nboth scores summed"]
    PB --> RRF

    RRF --> SORT["Sort by RRF score descending\nTake top 50 candidates"]

    SORT --> RE{"Reranker\npresent?"}

    RE -->|Yes — voyage rerank-2.5\nproduction default| RERANK["Cross-encoder rerank\nquery × each chunk text\nReturns top_k_rerank chunks\nDeep=15 Analytical=12 Focused=10 Quick=10"]
    RE -->|No — RERANKER_ENABLED=false\ndev/eval mode only| PASS["Return top n_results\ndirectly from RRF"]

    RERANK --> OUT["Return list of SourceChunk\nmost relevant first"]
    PASS --> OUT
```

## Why hybrid?

Legal documents use precise terms of art — `BART`, `Four-Factor Analysis`, `Section 169A`,
`RPG`. Pure semantic search can miss exact term matches when the query uses different
phrasing. FTS is strong on exact-match; vector search handles semantic similarity.
Combining both with RRF rewards agreement between the two methods.

## RRF formula

```
score(chunk) = Σ  1 / (k + rank_i)
```

`k = 60` is the damping constant (`retriever.py:_RRF_K`). If a chunk appears in both
result sets, its scores are summed — rewarding chunks that both methods agree on.
A chunk ranked #1 in vector and #1 in FTS scores `2 × (1/61) ≈ 0.033`.
A chunk ranked #1 in only one method scores `1/61 ≈ 0.016`.

## Why PostgreSQL FTS instead of BM25?

The previous BM25 used an in-memory pickle file rebuilt at startup. Two problems:
1. **Race condition**: concurrent workers could overwrite each other's saves
2. **Stale index**: documents ingested after startup were invisible until restart

`tsvector` generated column + GIN index lives in the same table as chunks — always
in sync, no maintenance needed (`shared/db/vector_store.py: fts_search()`).

## Relevant files

| File | Role |
|------|------|
| `query/retriever.py` | `HybridRetriever` — the full pipeline |
| `query/reranker.py` | `VoyageReranker` cross-encoder wrapper |
| `shared/db/vector_store.py` | `query()` (pgvector) and `fts_search()` (FTS) |
| `shared/embedder/embedder.py` | `VoyageEmbedder.embed_query()` |
| `query/tier_config.py` | Per-tier `top_k_rerank` values |
