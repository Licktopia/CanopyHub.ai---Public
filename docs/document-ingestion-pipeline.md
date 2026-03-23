# Document Ingestion Pipeline

What happens inside the Celery worker after a file is uploaded.
Orchestrated by `ingestion/ingestion_service.py: IngestionService.ingest_document()`.

## Flow Chart

```mermaid
flowchart TD
    START["ingest_document_task fires\nCelery worker picks up job"] --> BRANCH{"File type?"}

    BRANCH -->|.pdf| PDF_PARSE
    BRANCH -->|.xlsx| XL_PARSE

    subgraph "Step 1 — Parse"
        PDF_PARSE["PDFParser.parse\npdf_parser.py\nPyMuPDF + pdfplumber"]
        PDF_PARSE --> TOC{"Embedded TOC\ncoverage >= 10%?"}
        TOC -->|Yes — use embedded TOC| TOCOK["Map pages to section titles\nvia TOC entries"]
        TOC -->|No — too sparse / missing| LLMTOC["LLM TOC extraction\nHaiku reads TOC page text\nreturns structured JSON\nFallback: font-size header detection"]
        TOCOK & LLMTOC --> ABBREV["LLM abbreviation extraction\nHaiku scans full doc\nfor 'X means Y' patterns\nFallback: regex heuristic"]
        ABBREV --> CITATION["Citation metadata extraction\n(PDF only, non-blocking)\nHaiku classifies doc type\n+ extracts Bluebook fields"]
        CITATION --> PDF_OUT["ParsedDocument\n— list of ParsedBlocks\n— page_count, toc, abbreviations\n— citation_metadata"]

        XL_PARSE["ExcelParser.parse\nexcel_parser.py\nopenpyxl"]
        XL_PARSE --> XL_TIER{"Sheet complexity?\n>80 rows OR >3 header patterns\nOR >15 columns"}
        XL_TIER -->|Simple — Tier 1| XL_HEURISTIC["Heuristic layout detection\nFirst dense row = headers"]
        XL_TIER -->|Complex — Tier 2| XL_LLM["Claude layout detection\nHaiku identifies header rows"]
        XL_HEURISTIC & XL_LLM --> XL_OUT["ParsedDocument\none block per logical table section\nsheet index as page_number\nsheet name as doc_page_numbers"]
    end

    PDF_OUT & XL_OUT --> CHUNK

    subgraph "Step 2 — Chunk"
        CHUNK["Chunker.chunk\nchunker.py\nSection-aware splitting\n~600 tokens, ~100 overlap\nTables kept as complete units\nComplex tables flagged for vision"]
        CHUNK --> CHUNK_OUT["list of DocumentChunk\nwith metadata:\npage_numbers, section_title\nchunk_type, entity_mentions"]
    end

    CHUNK_OUT --> VISION_BRANCH{"Excel file?"}

    VISION_BRANCH -->|Yes — skip vision| ENTITY_STEP
    VISION_BRANCH -->|No — PDF| FIG_EXTRACT

    subgraph "Steps 3 & 4 — Vision (PDF only)"
        FIG_EXTRACT["FigureExtractor.extract_figures\nfigure_extractor.py\nClaude Vision describes\neach image page\nReplaces placeholder chunks"]
        FIG_EXTRACT --> TABLE_EXTRACT["FigureExtractor.extract_complex_tables\nClaude Vision describes\nmerged-cell tables\npreserves column relationships"]
        TABLE_EXTRACT --> MERGE["Merge: text chunks\n+ figure chunks\n+ table description chunks"]
    end

    MERGE --> ENTITY_STEP

    subgraph "Step 5 — Entity Extraction (optional)"
        ENTITY_STEP{"ENTITY_EXTRACTION\n_ENABLED?"}
        ENTITY_STEP -->|Yes| ENTITY["EntityExtractor.extract\nentity_extractor.py\nHaiku — 10 chunks/call\n5-min prompt cache\n12 entity types\nAnnotates entity_mentions\non each chunk"]
        ENTITY_STEP -->|No| SKIP_ENTITY["Skip — no entity index"]
        ENTITY --> ENTITY_OUT["all_chunks annotated\n+ DocumentEntityIndex"]
        SKIP_ENTITY --> ENTITY_OUT2["all_chunks unchanged\nentity_index = None"]
    end

    ENTITY_OUT & ENTITY_OUT2 --> EMBED

    subgraph "Step 6 — Embed"
        EMBED["Embedder.embed_chunks\nembedder.py\nVoyage API: voyage-law-2\ninput_type='document'\nBatched with progress callback"]
        EMBED --> EMBED_OUT["list of EmbeddedChunk\ntext + metadata + dense vector"]
    end

    EMBED_OUT --> STORE

    subgraph "Step 7 — Store"
        STORE["vector_store.register_document\nInsert documents table row\nFK must exist before chunks\nStores quality signals:\navg_chars_per_chunk\nsection_title_coverage\nvision_chunk_count etc."]
        STORE --> ADD_CHUNKS["vector_store.add_chunks\nBatches of 500\nInsert into chunks table\npgvector + tsvector auto-maintained"]
        ADD_CHUNKS --> ENT_STORE{"entity_index\npresent?"}
        ENT_STORE -->|Yes| STORE_ENT["vector_store.store_entity_index\nStored in document registry\nnot re-embedded"]
        ENT_STORE -->|No| DONE
        STORE_ENT --> DONE
    end

    DONE["Celery task returns SUCCESS\ndocument_id in result\nFrontend poll sees COMPLETE"]
```

## Step count

Steps vary depending on configuration:
- **With entity extraction (PDF)**: 8 steps (parse + citation extraction, chunk, figures, tables, entities, embed, store)
- **Without entity extraction (PDF)**: 7 steps (parse + citation extraction, chunk, figures, tables, embed, store)
- **Excel**: skips citation extraction and steps 3 & 4 (no images or Bluebook citations in spreadsheets)

The `on_progress` callback fires at each step, updating the Celery PROGRESS state
so the frontend progress bar stays responsive.

## Relevant files

| File | Role |
|------|------|
| `ingestion/ingestion_service.py` | Pipeline orchestration |
| `ingestion/pdf_parser.py` | PDF parsing (PyMuPDF + pdfplumber + LLM TOC/abbrev) |
| `ingestion/excel_parser.py` | Excel parsing (openpyxl, two-tier heuristic + Claude) |
| `ingestion/chunker.py` | Section-aware chunking |
| `ingestion/figure_extractor.py` | Vision pipeline (figures + complex tables); loads per-program prompts |
| `ingestion/citation_extractor.py` | Bluebook citation metadata extraction (doc type classification + field extraction) |
| `ingestion/entity_extractor.py` | Named entity extraction (12 types); loads per-program taxonomy |
| `shared/embedder/embedder.py` | VoyageEmbedder |
| `shared/db/vector_store.py` | PostgreSQL storage (chunks + document registry) |
| `ingestion/domain/programs/global/entity_taxonomy.yaml` | Default 12 entity type definitions |
| `ingestion/domain/programs/{program}/entity_taxonomy.yaml` | Program-specific entity overrides (`regional_haze`, `naaqs`) |
| `ingestion/domain/programs/{program}/figure_extraction.txt` | Program-specific figure extraction prompt |
