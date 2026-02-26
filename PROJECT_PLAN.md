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

### Future Adaptability

The architecture is designed so it could be forked or adapted for other types of environmental law documents (EIS documents, permit applications, etc.) in the future, but the current scope, glossary, templates, and chunking strategies are all tailored specifically to SIP documents.

## Problem Statement

Environmental lawyers routinely work with SIP documents and related EPA actions that are 100-500+ pages long. These documents contain a mix of legal reasoning, technical data, regulatory citations, and policy arguments. Currently, attorneys must manually read and annotate these documents to find relevant content — a process that can take days per document.

### Key Requirements

- **Precision over creativity**: Answers must be grounded in the source document. No hallucination.
- **Exact citations**: Every assertion in the tool's response must reference specific page numbers and quote the source text, so the lawyer can verify.
- **Factual information extraction**: The tool should accurately report what the document says about a given topic — the lawyer will handle the legal analysis and argument development themselves.
- **Regulatory awareness**: Understanding of environmental law terminology (BART, reasonable progress, Class I areas, visibility impairment, Four-Factor Analysis, SIP requirements, etc.)
- **Document structure preservation**: Must handle tables, footnotes, cross-references, section hierarchies.

---

## Tech Stack

| Component | Technology | Rationale |
|-----------|-----------|-----------|
| Backend | Python + FastAPI | Industry standard for AI/ML APIs |
| Frontend | React | Developer has prior experience |
| PDF Processing | PyMuPDF (fitz) + pdfplumber | PyMuPDF for text/structure, pdfplumber for tables |
| Embeddings (Phase 1-3) | `BAAI/bge-m3` via sentence-transformers (local on RTX 4090) | Free, fast, 8192 token context, supports dense+sparse retrieval natively |
| Embeddings (Phase 4+) | `voyage-law-2` (Voyage AI API) | Legal-specific model, tops legal retrieval benchmarks, 16K context, 50M free tokens |
| Reranker (Phase 4+) | Voyage `rerank-2.5` or Cohere `rerank-english-v3.0` | Cross-encoder reranking reduces hallucinations ~35%, major quality boost |
| Vector Database | ChromaDB (dev) → pgvector or Pinecone (prod) | ChromaDB is zero-config for local dev |
| LLM | Claude API (Anthropic) via LiteLLM | Strong reasoning, long context, good at following citation instructions |
| LLM Abstraction | LiteLLM | Unified interface over 100+ models — swap between Claude, GPT-4o, Gemini, local models by changing a config string. Enables provider A/B testing without code changes. |
| Search | Hybrid: semantic (vector) + keyword (BM25 via rank_bm25) | Legal docs need both semantic understanding and exact term matching |
| GPU | RTX 4090 (local dev) | Embedding generation, potential local model experimentation |

### Key Python Packages

```
fastapi
uvicorn
anthropic
chromadb
sentence-transformers
PyMuPDF (fitz)
pdfplumber
rank_bm25
python-multipart
pydantic
torch
voyageai                          # Phase 4: legal-specific embeddings + reranking
litellm                           # LLM provider abstraction — unified interface for Claude, OpenAI, Gemini, etc.
mcp                               # Phase 6: MCP server SDK
```

---

## Architecture

```
┌─────────────────────────────────────────────────────────────┐
│                     React Frontend                          │
│  ┌──────────┐  ┌──────────────┐  ┌───────────────────────┐  │
│  │  Upload   │  │  Chat/Query  │  │  Source Citation Panel │  │
│  │  Interface│  │  Interface   │  │  (highlighted passages)│  │
│  └──────────┘  └──────────────┘  └───────────────────────┘  │
└──────────────────────┬──────────────────────────────────────┘
                       │ REST API
┌──────────────────────┴──────────────────────────────────────┐
│                    FastAPI Backend                           │
│                                                             │
│  ┌─────────────────┐  ┌──────────────────────────────────┐  │
│  │  Ingestion       │  │  Query Engine                    │  │
│  │  Pipeline        │  │                                  │  │
│  │  ┌────────────┐  │  │  1. Embed query                  │  │
│  │  │ PDF Parse  │  │  │  2. Hybrid search (vector + BM25)│  │
│  │  │ → Chunk    │  │  │  3. Re-rank results              │  │
│  │  │ → Embed    │  │  │  4. Send to Claude with context  │  │
│  │  │ → Store    │  │  │  5. Return answer + citations    │  │
│  │  └────────────┘  │  │                                  │  │
│  └─────────────────┘  └──────────────────────────────────┘  │
│                                                             │
│  ┌──────────────────────────────────────────────────────┐   │
│  │  ChromaDB (Vector Store) + BM25 Index                │   │
│  │  Metadata: page_num, section_title, doc_id, chunk_id │   │
│  └──────────────────────────────────────────────────────┘   │
└─────────────────────────────────────────────────────────────┘
```

---

## Document Bundle Model

SIP filings are not single documents. A state's Regional Haze SIP submission typically consists of a main document plus multiple appendices (A–Y or more), sometimes delivered as separate PDFs and sometimes combined. Related EPA actions (proposal, final rule, RTC) are filed separately but belong to the same legal proceeding. The bundle model groups related documents so they can be queried together as a unit.

### Data Model

**Bundle** — the logical filing package:
```
bundle_id: UUID
title: str             # e.g., "Hawaii 2024 Regional Haze SIP"
created_at: datetime
```

**Document** — a single ingested PDF with an optional pointer to its bundle:
```
document_id: UUID
bundle_id: UUID | None    # None = standalone / unassigned
role: str | None          # Free text: "main", "Appendix C — Traffic Analysis", "supporting", etc.
```

**Chunk** (ChromaDB metadata) — includes `bundle_id` so bundle-scoped searches can filter at the vector store level without a two-step lookup.

### Query Scoping

| Scope | How |
|-------|-----|
| Single document | `document_id=X` |
| Entire bundle (primary use case) | `bundle_id=Y` |
| All documents / cross-bundle | no filter |

### Design Notes

- **Appendices as physical PDFs vs. embedded**: Sometimes all appendices are in one PDF; sometimes each is a separate file. The bundle model handles both — a document's `role` describes its logical place in the filing regardless of physical delivery.
- **Supporting documents**: Non-appendix documents belonging to the same filing (technical memos, reference documents) are assigned to the bundle with an appropriate `role` label.
- **Standalone documents**: A document can exist without a bundle (`bundle_id=None`) — useful before a bundle has been assigned.
- **Cross-bundle queries**: Not needed initially but supported by design — omit the filter to search across all ingested documents.
- **`role` is free text**: Labels like `"Appendix C — Traffic Analysis"` are more useful in citations than an opaque enum. Filtering *by* role is not a primary use case.

### Storage

Bundles are tracked in a `bundle_registry.json` file alongside the existing `document_registry.json`. The `bundle_id` is stored in each chunk's ChromaDB metadata so bundle-scoped filtering happens at the vector store level.

---

## Phased Implementation Plan

### Phase 1: Document Ingestion Pipeline (Week 1-2)

**Goal:** Upload a PDF → parse it → chunk it intelligently → embed → store in vector DB.

#### Tasks:
1. **Project setup**: Python project with FastAPI, virtual environment, dependencies
2. **PDF parsing module** (`app/ingestion/pdf_parser.py`):
   - Extract text with page number tracking using PyMuPDF
   - Preserve section headers and hierarchy
   - Extract tables separately using pdfplumber
   - Handle multi-column layouts
   - **Figure handling (Phase 1 — caption/context extraction)**:
     - PyMuPDF identifies content blocks as text or image — when an image block is encountered, record its page number and bounding box but do not attempt to process pixel content
     - Extract the figure caption (text block immediately following the image) and store it with the chunk
     - Extract any `Figure X-X` references from surrounding paragraphs — the surrounding text in regulatory documents typically describes what the figure shows
     - For likely non-data images (e.g., full-page images near document start suggesting cover photos or facility photographs), insert a placeholder `[Figure: photograph, page X — no data extracted]` in the chunk rather than skipping silently
     - Store `has_figure: true` and `figure_caption: "..."` in chunk metadata so callers know a figure is present
3. **Chunking module** (`app/ingestion/chunker.py`):
   - Section-aware chunking (don't split mid-section when possible)
   - Target chunk size: ~500-800 tokens with ~100 token overlap
   - Each chunk carries metadata: page_number(s), section_title, document_id
   - Special handling for tables (keep as complete units)
4. **Embedding module** (`app/ingestion/embedder.py`):
   - **Design as a swappable interface** — abstract base class so you can swap models easily later
   - Load `BAAI/bge-m3` via sentence-transformers on GPU (8192 token context, supports dense+sparse)
   - Batch embedding generation
   - This model is the best local starting point: free, long context for legal chunks, and natively supports both dense and sparse retrieval
   - In Phase 4, you'll add a `VoyageLawEmbedder` implementation that calls the voyage-law-2 API instead
5. **Storage module** (`app/ingestion/store.py`):
   - ChromaDB collection setup
   - Store chunks with embeddings and metadata
   - BM25 index creation for keyword search
6. **Ingestion API endpoint**: `POST /api/documents/upload`

#### Definition of Done:
- Upload a Regional Haze SIP PDF
- Verify chunks make sense (no mid-sentence splits, correct page numbers)
- Run a simple similarity search and get relevant chunks back

#### Key Learning Concepts:
- How embeddings represent semantic meaning
- Why chunking strategy matters (garbage in = garbage out)
- Vector database fundamentals
- Trade-offs in chunk size (too small = no context, too large = noise)

---

### Phase 2: Query Engine & Claude Integration (Week 2-3)

**Goal:** Ask a question → retrieve relevant chunks → get a precise, cited answer from Claude, with domain-aware prompting that understands environmental law concepts.

#### Tasks:
1. **Retrieval module** (`app/query/retriever.py`):
   - Embed the user's query
   - Vector similarity search (top-k from ChromaDB)
   - BM25 keyword search
   - Merge and re-rank results (Reciprocal Rank Fusion)
   - Return top N chunks with metadata
2. **Domain glossary and context** (`app/query/domain_context.py`):
   - Build a glossary of SIP-related terms, abbreviations, and their regulatory significance
   - This gets injected into the prompt alongside retrieved chunks to help Claude interpret domain jargon
   - Examples:
     ```
     BART = Best Available Retrofit Technology — required under Section 169A of the Clean Air Act
       for major sources that may cause or contribute to visibility impairment at Class I areas.
       The four statutory BART factors are: (1) cost of compliance, (2) energy and non-air quality
       environmental impacts, (3) existing pollution control technology in use, (4) remaining useful life.
     
     Four-Factor Analysis = An analysis of potential emission reduction measures evaluated
       against the four "reasonable progress" factors under 40 CFR 51.308(f)(2): (1) cost of
       compliance, (2) time necessary for compliance, (3) energy and non-air quality environmental
       impacts of compliance, (4) remaining useful life of the source. Used to determine whether
       emission reduction measures are necessary to make reasonable progress. May be conducted by
       the facility owner, the state agency, or both.
     
     Class I Area = National parks and wilderness areas given special visibility protection under the
       Clean Air Act (e.g., Grand Canyon, Shenandoah). Federal Land Managers (FLMs) have an
       affirmative responsibility to protect air quality related values (AQRVs) in these areas.
     
     SIP = State Implementation Plan — a state's plan for implementing Clean Air Act requirements,
       submitted to EPA for approval. Regional Haze SIPs must address BART, reasonable progress,
       and long-term strategy for restoring natural visibility conditions.
     
     EPA Proposal = An EPA notice of proposed rulemaking proposing to approve, partially approve,
       or disapprove a state's SIP submission. Published in the Federal Register with a public
       comment period.
     
     EPA Final Rule / Final Action = EPA's final decision on a SIP submission, issued after
       considering public comments on the proposal. Includes a Response to Comments (RTC) document.
     
     RTC = Response to Comments — the document in which EPA responds to public comments received
       on a proposed rule. Often published alongside or as part of the final rule.
     
     Reasonable Progress = The requirement under 40 CFR 51.308(d)(1) for states to make
       reasonable progress toward natural visibility conditions at Class I areas by 2064.
     
     FLM = Federal Land Manager — typically National Park Service or US Fish & Wildlife Service.
       FLMs must be consulted during SIP development and can submit formal comments on whether
       a state's plan adequately protects Class I areas.
     
     RPG = Reasonable Progress Goal — the visibility improvement target a state commits to for
       each Class I area in a given planning period.
     
     URP = Uniform Rate of Progress — the "glide path" from current visibility conditions to
       natural conditions by 2064, used as a benchmark for evaluating reasonable progress.
     ```
   - **This glossary should be developed with the lawyer** — they know which terms and relationships matter most
   - Start small (20-30 key terms), expand based on what queries reveal as gaps
   - Stored as a structured file (JSON or YAML) so it's easy to maintain and extend
3. **Prompt engineering** (`app/query/prompts.py`):
   - **This is where most of the "regulatory awareness" lives — invest heavily here**
   - System prompt with three components:
     a. **Role and domain expertise** — tells Claude what it is and what it knows about SIPs
     b. **Citation rules** — enforces grounded, verifiable answers
     c. **Domain glossary** — injected from `domain_context.py`
   - Query types the tool should handle well:
     - **Factual extraction**: "What emission limits does this SIP propose for [facility]?"
     - **Analysis identification**: "Did the state do a Four-Factor Analysis for [facility]? What did it find?"
     - **Topic summary**: "What does this document say about visibility impairment at [Class I area]?"
     - **EPA characterization**: "How does EPA characterize the state's reasonable progress goals in this proposal?"
     - **Comment/response extraction**: "What comments did EPA receive on [topic] and how did EPA respond?"
     - **Completeness check**: "Does this SIP's BART analysis address all four statutory factors for [facility]?"
     - **Cross-reference**: "Which facilities are discussed in this document and what analyses were done for each?"
   - Prompt template that includes retrieved chunks with clear source markers
   - **Iterate with the lawyer** — test queries, review answers, refine prompts based on what's missing or wrong
4. **Specialized query templates** (`app/query/templates.py`):
   - Pre-built query templates that help the lawyer quickly extract structured information from SIP documents
   - These are **information extraction templates**, not argument generators — the lawyer does the legal reasoning
   - **SIP analysis templates:**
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
     
     Facility Overview:
       "List all facilities discussed in this document and for each one, summarize:
        1. What type of facility is it and where is it located?
        2. What analyses were conducted (BART, Four-Factor, other)?
        3. What emission limits or controls are proposed or required?
        4. What is the current status or disposition?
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
   - These templates are exposed in the UI so the lawyer can select one or use free-form queries
   - **The lawyer should help design and refine these** — they represent the actual information the lawyer needs to extract
   - Free-form queries are equally important — the templates are shortcuts, not constraints
5. **LLM integration** (`app/query/llm.py`):
   - **Design as a swappable interface** — abstract base class with concrete implementations, same pattern as the embedder
   - Use LiteLLM as the underlying abstraction layer — single call works for Anthropic, OpenAI, Gemini, and 100+ other models
   - Two model tiers controlled by env vars:
     - `CLAUDE_MODEL_HEAVY` (default: `claude-sonnet-4-6`) — main RAG answer generation, where accuracy is non-negotiable
     - `CLAUDE_MODEL_LIGHT` (default: `claude-haiku-4-5`) — lightweight tasks: query classification, figure description, chunk summarization
   - Send query + retrieved context + domain glossary to the LLM
   - Parse response to extract citations
   - Streaming support for long answers
   - **Important caveat**: switching LLM providers is not just a config change — different models behave differently on the same prompt. Always re-run the evaluation suite when swapping models to verify citation quality hasn't degraded.
6. **Query API endpoint**: `POST /api/query`
   - Accepts: `{ query, template?: string, document_id?: string, bundle_id?: string }`
   - `document_id` scopes search to a single document; `bundle_id` scopes to all documents in a bundle; omitting both searches everything
   - `template` optionally selects a pre-built query template
7. **Evaluation harness** (`app/eval/`):
   - Use sample desired outcomes to test retrieval quality
   - Measure: Are the right chunks being retrieved? Are citations accurate?
   - Test domain awareness: Does Claude correctly interpret BART, RPG, FLM, etc. in context?
   - Test extraction accuracy: Does Claude accurately report what the document says vs adding its own interpretation?

#### System Prompt Design (Critical):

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

DOMAIN REFERENCE:
{domain_glossary}

DOCUMENT EXCERPTS:
{retrieved_chunks}

USER QUERY:
{query}
```

#### How Regulatory Awareness Is Distributed Across the System:

| Layer | What It Handles | How |
|-------|----------------|-----|
| **System Prompt** | Claude's role, SIP expertise, information extraction approach | Prompt text in `prompts.py` |
| **Domain Glossary** | Term definitions, abbreviations, regulatory relationships | Structured data in `domain_context.py`, injected into prompt |
| **Query Templates** | Structured information extraction for common SIP analysis tasks | Pre-built templates in `templates.py` |
| **Chunking** | Recognizing SIP document structure (BART sections, facility analyses, Four-Factor Analyses) | Section-header pattern matching in `chunker.py` |
| **Claude's Training** | General knowledge of environmental law, Clean Air Act, EPA processes | Already present — no training needed |

The key insight: **you don't train or fine-tune a model for domain awareness**. Instead, you encode domain expertise into the prompt layer through collaboration with the lawyer. This is cheaper, faster to iterate, and easier to maintain than any model training approach.

#### Domain Entity Taxonomy

SIP documents contain a rich set of named entities beyond just facilities. Extracting and indexing these at ingestion time enables precise query routing, chunk pre-filtering, and exhaustive enumeration queries (e.g., "list all Class I areas affected by this SIP").

**This taxonomy should be refined with the lawyer** — they know which entity types appear in practice and which matter most for their work. The canonical taxonomy definition lives in `data/domain/entity_taxonomy.yaml`, which also contains extraction prompts and known values for each entity type.

| Entity Type | Description | Examples |
|---|---|---|
| **Facilities / Emission Sources** | Named industrial facilities subject to analysis or regulation | Huntington Power Equip LLC, AES Shady Point, Muskogee Power Plant Unit 4 |
| **Class I Areas** | Designated wilderness areas, national parks, and national monuments given special visibility protection under the Clean Air Act | Caney Creek Wilderness, Upper Buffalo Wilderness, Guadalupe Mountains National Park |
| **Geographic Locations** | States, counties, cities — both where sources are located and where receptors are affected | Arkansas, Sebastian County, Shreveport Louisiana |
| **Air Quality Regions** | Air quality control regions (AQCRs) and airsheds | Central States Air Quality Study region |
| **Pollutants** | Named air pollutants and their abbreviations | SO₂, NOx, PM₁₀, PM₂.₅, VOC, ammonia |
| **Agencies** | Regulatory agencies and Federal Land Managers involved in the SIP process | EPA Region 6, ADEQ, U.S. Forest Service, National Park Service |
| **Regulatory Programs** | Named programs, analyses, or requirements applied to facilities | BART, Four-Factor Analysis, Reasonable Progress, Long-Term Strategy |
| **Source Categories** | Industry/equipment types used in grouping sources | Electric generating units (EGUs), industrial boilers, cement kilns, glass furnaces |

**How entity metadata is used:**

- **Document-level index**: aggregated roster of all entities found across all chunks — enables direct lookup ("list all facilities") without vector search
- **Chunk-level tags**: each chunk carries the entities found within it — enables pre-filtering retrieval to only chunks that mention a specific Class I area, facility, or pollutant before running vector similarity
- **Query routing**: detecting entity type in a user's query (e.g., "Mesa Verde" → Class I area) allows the system to bias retrieval toward chunks tagged with that entity

**Storage structure (document metadata):**
```json
{
  "document_id": "abc123",
  "entities": {
    "facilities": ["Huntington Power Equip LLC", "AES Shady Point"],
    "class_i_areas": ["Caney Creek Wilderness", "Upper Buffalo Wilderness"],
    "locations": ["Arkansas", "Sebastian County"],
    "pollutants": ["SO2", "NOx", "PM10"],
    "agencies": ["ADEQ", "EPA Region 6"],
    "source_categories": ["electric generating units", "industrial boilers"]
  }
}
```

**Implementation note**: Entity extraction is planned for Phase 4+ (see Task 7 in Phase 4). Until then, the entity index is populated at query time using a two-pass Light model approach rather than at ingestion time.

#### Definition of Done:
- Ask "Did the state do a Four-Factor Analysis for [facility]?" and get an accurate, cited answer reporting what the document says
- Ask "What emission limits does this SIP propose for [facility]?" and get precise, cited facts
- Use the Four-Factor Analysis Summary template and get a structured extraction covering all relevant elements
- Claude correctly interprets domain abbreviations (BART, RPG, FLM, Four-Factor Analysis, etc.) without confusion
- Claude reports what the document says without adding its own legal conclusions
- Citations are verifiable — page numbers match the actual document

#### Key Learning Concepts:
- RAG pipeline architecture
- Hybrid search and re-ranking
- Prompt engineering for grounded/cited responses — **the most important skill in applied AI**
- How domain expertise gets encoded into AI systems without model training
- Building evaluation frameworks for domain-specific AI tools
- The value of iterating with a domain expert (the lawyer)

---

### Phase 3: React Frontend (Week 3-4)

**Goal:** A usable web interface with document upload, query chat, and citation verification.

#### Tasks:
1. **Project setup**: React app with TypeScript, Tailwind CSS
2. **Document upload page**:
   - Drag-and-drop PDF upload
   - Upload progress indicator
   - Ingestion status (parsing, chunking, embedding, done)
   - Document library showing uploaded documents
3. **Query interface**:
   - Chat-style input for questions
   - Streaming response display
   - Suggested query templates for common legal analysis patterns
4. **Citation panel**:
   - When Claude cites [Page 47], user can click to see that passage
   - Side panel showing source chunks with highlighting
   - Option to view original PDF at the cited page
5. **Document management**:
   - List uploaded documents and bundles
   - Create a bundle (give it a title), assign documents to it, set each document's role
   - Select a bundle or individual document as the query scope
   - Delete documents or bundles

#### Definition of Done:
- Full workflow: upload PDF → wait for processing → ask questions → see cited answers → verify citations
- Responsive design that works on desktop

#### Key Learning Concepts:
- Building AI-powered UIs
- Streaming API responses to frontend
- Designing for trust (citation verification is key for legal users)

---

### Phase 4: Refinement, Model Comparison & Evaluation (Week 4-5)

**Goal:** Two parallel tracks — Path 1 strengthens the retrieval foundation for narrow queries (done first); Path 2 builds the agentic brain for complex multi-step queries (built on top of Path 1). Narrow query evaluation is preserved as an ongoing asset iterated with the lawyer over time.

#### Tasks:

**✅ Completed:**

1. **Vision pipeline for figure extraction** ✅ **COMPLETE** (`app/ingestion/figure_extractor.py`):
   - At ingestion time, identify pages containing images and render each as a PNG
   - Send full-page renders to Claude Haiku Vision with a classify-and-describe prompt
   - Return one DocumentChunk per data-bearing figure (chart, graph, map, diagram); skip photographs and decorative images
   - Figure chunks carry `chunk_type=FIGURE_DESCRIPTION`, page number, section title, figure label, and caption
   - Integrated into `IngestionService` between chunking and embedding; placeholder image chunks from the parser are replaced by vision-generated descriptions
   - Figure types by legal value: charts/graphs (high — deciview trends, emission rates, cost-effectiveness), maps (medium-high — Class I area locations, source-receptor relationships), technical diagrams (medium), facility photographs (low — skip)
   - Tested in `tests/test_figure_extractor.py`; integration test in `TestFigureExtractorIntegration` (marked `@pytest.mark.slow`)

**Path 1 — Strengthen the retrieval foundation (do first):**

2. **Add reranking layer**:
   - Retrieve broadly (top 50 chunks), then use a cross-encoder reranker to re-score and select top 15 for the Claude prompt
   - Options: Voyage `rerank-2.5` (200M free tokens), Cohere `rerank-english-v3.0`, or open-source `BAAI/bge-reranker-v2-m3`
   - Reranking has been shown to reduce LLM hallucinations by ~35% and is particularly impactful for legal documents where precise relevance matters
   - Measure impact: compare answer quality with and without reranking
   - **Do this before building the agentic brain** — every `query_documents` tool call the agent makes benefits directly from better reranking

**Path 2 — Agentic brain (builds on Path 1):**

3. **Agentic query brain** (`app/query/agent_service.py`): Replace static single-shot queries with a tool use loop — Claude decides which tools to call, in what order, and how many times, to answer complex multi-step questions. This supersedes multi-query retrieval: instead of pre-defining sub-queries from template structure, Claude dynamically decomposes the question itself.
   - **Tool use loop**: call Claude with tools + conversation history → if Claude returns a tool call, execute it and feed the result back → repeat until Claude returns a final answer → stream to user
   - **Tools exposed to Claude** (JSON schemas registered with LiteLLM):
     - `query_documents` — hybrid retrieval + cited answer for a single focused question; wraps existing `QueryService`
     - `list_documents` — returns indexed document inventory; wraps existing registry
     - `get_document_sections` — returns the section outline for a given document (section titles + page ranges extracted from parser metadata at ingestion time); helps Claude orient itself in a large document before making targeted `query_documents` calls; input: `{ document_id: string }`, output: `{ sections: [{ title, start_page, end_page }] }`
   - **Future tool (available after Task 7 is complete)**:
     - `list_entities` — queries the entity index built at ingestion time; input: `{ document_id?: string, entity_type: "facility" | "class_i_area" | "pollutant" | ... }`; output: `{ entities: [{ name, pages, mention_count }] }`; enables exhaustive enumeration queries like "list all facilities" without brittle trigger detection
   - **Conversation history**: `QueryRequest` gains `conversation_history: list[Message]` — client sends full history each request, server stays stateless (no session storage needed for single-user)
   - **New endpoint**: `POST /api/agent` alongside the existing `POST /api/query`; existing endpoint untouched (backwards compatible)
   - **Parallel tool calls**: Claude can request multiple tool calls in a single response; execute them concurrently with `asyncio.gather` rather than sequentially — a Four-Factor Analysis triggering 4 queries should run them in parallel
   - **Streaming**: agent streams the final answer token-by-token; tool call execution happens before streaming begins
   - LiteLLM supports tool use natively via the `tools` parameter on `litellm.completion()` — no new dependencies needed
   - **Edge cases to handle:**
     - *Max iterations*: hard cap of 10 tool calls per agent turn; on hitting the cap, make one final Claude call with all accumulated results asking it to synthesize what it has, with a note to the user that the answer may be incomplete
     - *Repetition detection*: if Claude calls the same tool with identical parameters twice, break the loop early and proceed to synthesis
     - *Tool execution failure*: return a structured error to Claude as the tool result (e.g., `{ "error": "Document not found" }`) rather than aborting — Claude will often adapt gracefully by trying a different approach; only abort for unrecoverable errors (LLM API down)
     - *Context window overflow*: cap tool result size by truncating chunk content in tool responses (full content is for the final synthesis prompt, not the loop history); if accumulated history approaches the context limit, summarize older tool results

4. **Agent reasoning trace in frontend**: Replace the static template sub-question display with a live trace of what the agent is doing — which tools it called, with what queries, and what they returned. This gives the lawyer transparency into the agent's reasoning without requiring them to pre-define sub-questions.
   - Show each tool call as a collapsible step above the final answer: `🔍 Queried: "What BART controls did Oklahoma propose for Unit 5?"` → expand to see retrieved excerpts
   - Stream tool call steps to the UI as they happen (before the final answer begins)
   - Final answer renders as before with full citations

**Ongoing refinement — narrow query eval iterated with lawyer:**

5. **Evaluation suite** (narrow queries only — kept separate from agent evaluation):
   - Create test cases from sample desired outcomes
   - Measure retrieval precision/recall
   - Measure answer accuracy and citation correctness
   - Track failure modes
   - This evaluation track covers the existing `POST /api/query` pipeline; agent evaluation is a separate future concern requiring LLM-as-Judge rather than ground truth annotation
6. **Embedding model comparison** (key learning exercise):
   - Benchmark `BAAI/bge-m3` (your Phase 1 local model) against `voyage-law-2` (legal-specific API model)
   - Use the same test queries and measure retrieval precision/recall for both
   - `voyage-law-2` outperforms general-purpose models by ~6% on legal retrieval benchmarks and has 16K token context — perfect for long legal sections
   - Voyage offers 50M free tokens for `voyage-law-2`, enough to re-embed your test documents
   - Also consider testing `BAAI/bge-large-en-v1.5` and `voyage-3-large` as additional comparison points
   - Document findings — this comparison is valuable portfolio material
7. **Entity extraction and indexing** (enables exhaustive enumeration queries like "list all facilities"):
   - Standard RAG retrieval is not suitable for "list all X" queries — it finds the most relevant chunks, not all chunks containing X
   - Extract all entity types defined in the **Domain Entity Taxonomy** (see Phase 2 domain section) at ingestion time, storing results in both chunk metadata and a document-level entity index
   - **Ingestion-time extraction**: for each chunk, run a Light model call — "Extract all named facilities, Class I areas, locations, pollutants, and agencies from this text. Return as structured JSON." Aggregate into the document entity index.
   - Once the entity index exists, register the `list_entities` tool with the agentic brain (Task 3) — the agent then handles enumeration queries naturally without any trigger detection
   - **Dependency**: `list_entities` tool in Task 3 is not available until this task is complete
8. **Chunking improvements**:
   - Refine chunk boundaries based on observed failures
   - Add overlapping context windows
   - Better table handling
9. **Retrieval improvements**:
   - Tune hybrid search weights (semantic vs keyword)
   - Based on model comparison results, select the best embedding model for production
10. **Prompt refinements**:
   - Handle edge cases (ambiguous queries, insufficient context)
   - Add query classification (factual vs argumentative vs comparative)
   - Improve citation formatting
11. **Multi-document support**:
   - Query across multiple documents
   - Cross-document comparison
12. **Evaluation process refinement**:
   - Replace upfront chunk ID annotation with **retrospective annotation**:
     - Run queries, see results, grade retrieved chunks and answers
     - More tractable than manually hunting through 300-page documents for relevant chunks
   - Shift from `expected_chunk_ids` (fragile, break on chunking changes) to `expected_pages` (stable across re-chunking):
     - Lawyer identifies relevant page numbers from the retrieved results
     - Evaluation checks if retrieved chunks cover those pages
   - Build an **interactive annotation CLI tool** (`scripts/annotate_eval.py`):
     - Loads queries from `test_cases.yaml` without expected values
     - Runs each query, displays retrieved chunks + LLM answer with formatting
     - Prompts lawyer to grade each chunk (relevant/not relevant) and the answer (correct/partial/wrong)
     - Automatically saves grades back to `test_cases.yaml` as ground truth
     - Future runs compare against these saved expectations
   - Implement **LLM-as-Judge approach** for continuous evaluation:
     - Use Claude to score retrieval quality (faithfulness, context relevance, answer relevance) without ground truth annotation
     - Good for regression testing and catching quality degradation after pipeline changes
   - Document the evaluation workflow in `EVALUATION.md` so the lawyer can contribute test cases without writing code

#### Key Learning Concepts:
- LLM evaluation methodology
- How domain-specific models compare to general-purpose models on real data
- The role of rerankers in production RAG pipelines
- Iterative improvement of RAG systems
- Understanding failure modes

---

### Phase 5: Cloud Deployment (Week 5-7)

**Goal:** Deploy as a web application accessible from anywhere.

#### Tasks:
1. **Containerization**: Docker + docker-compose
2. **Cloud infrastructure**:
   - Backend: AWS ECS/Fargate or GCP Cloud Run
   - Vector DB: Managed Pinecone or pgvector on managed Postgres
   - Document storage: S3 or GCS
   - Embeddings: Can run on CPU in cloud (slower but cheaper), or use API-based embeddings
3. **Authentication**: Simple auth (JWT-based) for the lawyer user(s)
4. **CI/CD pipeline**: GitHub Actions → build → deploy
5. **Monitoring**: Basic logging, error tracking, usage metrics

#### Key Learning Concepts:
- Productionizing AI applications
- Cost optimization (API costs, compute costs)
- Security considerations for legal documents

---

### Phase 6: MCP Server Integration (Week 8-9)

**Goal:** Expose the document analysis system as an MCP (Model Context Protocol) server, so it can be used as a tool inside Claude Desktop, Claude Code, or any MCP-compatible AI client.

#### Why This Matters:
MCP is Anthropic's open standard for connecting AI models to external tools and data. By wrapping your tool as an MCP server, the environmental lawyer can query their documents directly from Claude Desktop — no need to switch to a separate web app. This also positions the tool as a **plugin** that works inside any MCP-compatible client, opening a second distribution channel beyond the standalone web UI.

#### Background — How MCP Works:
- An **MCP server** exposes **tools** (functions the AI can call) and **resources** (data the AI can read)
- An **MCP client** (Claude Desktop, Claude Code, custom apps) discovers available tools and calls them
- Communication happens over stdio (local) or HTTP with SSE (remote/cloud)
- The protocol handles tool discovery, parameter schemas, and response formatting

#### Tasks:
1. **Learn MCP fundamentals**:
   - Read the MCP specification: https://modelcontextprotocol.io
   - Study existing MCP server examples (Anthropic provides reference implementations)
   - Understand the difference between tools (actions) vs resources (data) vs prompts (templates)
2. **Design the MCP tool interface**:
   - Define which capabilities to expose as MCP tools:
     ```
     Tool: query_documents
       - Input: { query: string, document_id?: string }
       - Output: { answer: string, citations: [...] }
     
     Tool: list_documents
       - Input: {}
       - Output: { documents: [{ id, name, page_count, upload_date }] }
     
     Tool: get_document_sections
       - Input: { document_id: string }
       - Output: { sections: [{ title, page_range, summary }] }
     
     Tool: upload_document
       - Input: { file_path: string, document_name?: string }
       - Output: { document_id: string, status: string, page_count: number }
     
     Tool: find_arguments
       - Input: { document_id: string, position: string, side: "for" | "against" | "both" }
       - Output: { arguments: [{ summary, citations, strength }] }
     
     Tool: compare_sections
       - Input: { document_id: string, topic_a: string, topic_b: string }
       - Output: { comparison: string, citations: [...] }
     ```
   - These tools reuse your existing FastAPI backend logic — MCP is an interface layer, not a rewrite
3. **Implement the MCP server** (`app/mcp/server.py`):
   - Use the official `mcp` Python SDK
   - Register tools with proper JSON schemas for parameters
   - Wire each tool handler to call your existing query/ingestion modules
   - Handle streaming responses for long answers
4. **Local testing with Claude Desktop**:
   - Configure Claude Desktop to connect to your MCP server
   - Test the full workflow: Claude Desktop → MCP server → your RAG pipeline → cited answer
   - Verify tool discovery, parameter validation, and error handling
5. **Remote MCP server (cloud deployment)**:
   - Adapt from stdio transport (local) to HTTP+SSE transport (remote)
   - Add authentication layer (API key or OAuth) for the remote endpoint
   - Deploy alongside your existing cloud infrastructure
6. **MCP resources** (optional enhancement):
   - Expose document metadata as MCP resources (not just tools)
   - This lets the AI client browse available documents and their structure before querying

#### Example User Experience:
```
Lawyer (in Claude Desktop): "I uploaded the Oklahoma Regional Haze SIP last week. 
What arguments does the state make for their BART determination for Unit 5 at 
the Muskogee power plant?"

Claude Desktop automatically:
1. Calls list_documents → finds the Oklahoma SIP
2. Calls find_arguments with the specific facility and "for" side
3. Returns a detailed answer with page citations from the SIP
```

#### Definition of Done:
- Claude Desktop can discover and call all defined tools
- Lawyer can query indexed documents entirely from within Claude Desktop
- Citations and page references work correctly through the MCP interface
- Error handling for edge cases (document not found, query too vague, etc.)

#### Key Learning Concepts:
- MCP protocol architecture (client/server, tools/resources/prompts)
- Designing good tool interfaces for AI consumption (clear schemas, good descriptions)
- The difference between building a UI for humans vs building tools for AI
- Remote vs local MCP deployment patterns
- How AI agents compose multiple tool calls to answer complex questions

---

## Project Structure

```
env-legal-analyzer/
├── CLAUDE.md                    # Claude Code project context
├── PROJECT_PLAN.md              # This file
├── requirements.txt
├── docker-compose.yml
├── .env.example                 # API keys, config
│
├── app/
│   ├── main.py                  # FastAPI app entry point
│   ├── config.py                # Settings and configuration
│   │
│   ├── ingestion/
│   │   ├── __init__.py
│   │   ├── pdf_parser.py        # PDF text/structure extraction
│   │   ├── chunker.py           # Intelligent chunking
│   │   ├── embedder.py          # Embedding generation (GPU)
│   │   └── store.py             # Vector DB storage
│   │
│   ├── query/
│   │   ├── __init__.py
│   │   ├── retriever.py         # Hybrid search + re-ranking
│   │   ├── llm.py               # Claude API integration
│   │   ├── prompts.py           # System prompts and citation rules
│   │   ├── templates.py         # Specialized analysis templates (BART review, RP eval, etc.)
│   │   └── domain_context.py    # Environmental law glossary and term definitions
│   │
│   ├── eval/
│   │   ├── __init__.py
│   │   ├── test_cases.py        # Evaluation test cases
│   │   └── evaluator.py         # Evaluation runner
│   │
│   ├── api/
│   │   ├── __init__.py
│   │   ├── documents.py         # Document upload/management endpoints
│   │   └── queries.py           # Query endpoints
│   │
│   ├── mcp/                     # Phase 6: MCP server
│   │   ├── __init__.py
│   │   ├── server.py            # MCP server entry point and tool registration
│   │   └── tools.py             # Tool handler implementations (wrappers around existing logic)
│   │
│   └── models/
│       ├── __init__.py
│       └── schemas.py           # Pydantic models
│
├── frontend/                    # React app (Phase 3)
│   ├── package.json
│   ├── src/
│   │   ├── App.tsx
│   │   ├── components/
│   │   │   ├── DocumentUpload.tsx
│   │   │   ├── QueryChat.tsx
│   │   │   └── CitationPanel.tsx
│   │   └── api/
│   │       └── client.ts
│   └── ...
│
├── data/
│   ├── documents/               # Uploaded PDFs
│   ├── chroma/                  # ChromaDB persistence
│   └── domain/                  # Domain knowledge files
│       ├── glossary.yaml        # Environmental law terms and definitions
│       └── sip_structure.yaml   # Common SIP document section patterns (for chunking hints)
│
└── tests/
    ├── test_pdf_parser.py
    ├── test_chunker.py
    ├── test_retriever.py
    └── test_integration.py
```

---

## Environment Variables

```env
ANTHROPIC_API_KEY=sk-ant-...

# LLM model selection — uses LiteLLM format: "anthropic/claude-sonnet-4-6", "openai/gpt-4o", etc.
CLAUDE_MODEL_HEAVY=anthropic/claude-sonnet-4-6   # Main RAG answer generation — accuracy-critical
CLAUDE_MODEL_LIGHT=anthropic/claude-haiku-4-5    # Query classification, figure description, summaries

# Embedding configuration — swap between local and API models
EMBEDDING_PROVIDER=local                          # "local" or "voyage"
LOCAL_EMBEDDING_MODEL=BAAI/bge-m3                  # Phase 1-3: local model on GPU
VOYAGE_API_KEY=pa-...                              # Phase 4+: for voyage-law-2
VOYAGE_EMBEDDING_MODEL=voyage-law-2                # Legal-specific embeddings
VOYAGE_RERANK_MODEL=rerank-2.5                     # Phase 4+: reranker

CHROMA_PERSIST_DIR=./data/chroma
UPLOAD_DIR=./data/documents
CHUNK_SIZE=600
CHUNK_OVERLAP=100
TOP_K_RETRIEVAL=20                                 # Initial broad retrieval
TOP_K_RERANK=5                                     # After reranking (Phase 4+)
TOP_K_RESULTS=10                                   # Without reranking (Phase 1-3)
```

---

## Future Enhancements (Post-MVP)

- **Annotation system**: Lawyer can highlight and annotate passages, saved alongside the document
- **Comparison mode**: Upload two versions of a SIP and highlight differences
- **Template queries**: Pre-built query templates for common environmental law analyses (BART review, reasonable progress, visibility analysis)
- **Export**: Generate a research memo from query results
- **Multi-user**: Team collaboration with shared document libraries
- **Fine-tuned embeddings**: Train domain-specific embeddings on environmental law corpus for better retrieval

---

## Embedding Model Strategy

The embedding model is the most impactful component in a RAG system — it determines whether the right chunks are retrieved. The architecture is designed to make the embedding model easily swappable so you can benchmark alternatives.

### Phase 1-3: Local Model (BAAI/bge-m3)
- **Why**: Free, runs on your RTX 4090, 8192 token context (important for longer legal sections), supports both dense and sparse retrieval natively
- **Trade-off**: General-purpose — doesn't understand legal jargon as deeply as a domain-specific model
- **How**: Via `sentence-transformers` library, loaded on GPU

### Phase 4+: Legal-Specific Model (voyage-law-2)
- **Why**: Purpose-built for legal retrieval, trained on massive legal corpora, 16K token context, outperforms general models by ~6% on legal benchmarks
- **Trade-off**: API-based (requires network, has per-token cost), but 50M tokens free to start
- **How**: Via `voyageai` Python SDK

### Phase 4+: Reranker (voyage rerank-2.5 or Cohere rerank-english-v3.0)
- **Why**: Cross-encoders examine query-document pairs together for deeper relevance scoring. Studies show ~35% reduction in hallucinations. Particularly impactful for legal documents.
- **Pattern**: Retrieve 20-50 chunks broadly → reranker scores and selects top 3-5 → send to Claude
- **How**: Simple API call after initial retrieval, minimal code change

### Other Models Worth Testing
| Model | Type | Notes |
|-------|------|-------|
| `BAAI/bge-large-en-v1.5` | Local, open-source | Strong English-only model, smaller than bge-m3 |
| `Qwen3-Embedding-8B` | Local, open-source | Current MTEB multilingual leader, 32K context, but requires ~16GB VRAM |
| `voyage-3-large` | API (Voyage) | Voyage's best general-purpose model, good comparison point vs voyage-law-2 |
| `text-embedding-3-large` | API (OpenAI) | Industry standard, good baseline comparison |
| `Cohere embed-v4` | API (Cohere) | Current MTEB English leader |

### Key Principle
Always benchmark on YOUR data. Generic benchmark scores don't always translate to your specific domain. The swappable embedder interface makes this easy — re-embed the same documents, run the same test queries, compare precision/recall.

---

## LLM Model Strategy

The LLM layer uses LiteLLM as a provider-agnostic abstraction. Like the embedder, it is designed as a swappable interface so models can be changed by config, not code.

### Model Tiers

Not every task requires the most capable model. Two tiers keep costs down without sacrificing accuracy where it matters:

| Tier | Env Var | Default | Used For |
|------|---------|---------|----------|
| Heavy | `CLAUDE_MODEL_HEAVY` | `anthropic/claude-sonnet-4-6` | Main RAG answer generation — citation-critical, legal accuracy |
| Light | `CLAUDE_MODEL_LIGHT` | `anthropic/claude-haiku-4-5` | Query classification, figure description, chunk summarization |

Haiku is ~20x cheaper than Sonnet. Using it for lightweight tasks significantly reduces cost at scale without affecting answer quality.

### Provider Switching via LiteLLM

LiteLLM provides a single unified interface over 100+ models using the OpenAI-compatible format. Changing provider is a config change, not a code change:

```
CLAUDE_MODEL_HEAVY=anthropic/claude-sonnet-4-6   # Anthropic
CLAUDE_MODEL_HEAVY=openai/gpt-4o                 # OpenAI
CLAUDE_MODEL_HEAVY=gemini/gemini-2.0-flash        # Google
```

### Important Caveat

Switching providers is not purely mechanical. Different models respond differently to the same prompt — especially for structured tasks like citation formatting and instruction following. **Always re-run the evaluation suite after swapping models** to verify output quality has not degraded. The abstraction makes swapping *possible*; the evaluation framework makes it *safe*.

### LLM Models Worth Testing

| Model | Provider | Notes |
|-------|----------|-------|
| `claude-sonnet-4-6` | Anthropic | Default heavy model — strong instruction following, good citation formatting |
| `claude-haiku-4-5` | Anthropic | Default light model — fast, cheap, good for classification tasks |
| `gpt-4o` | OpenAI | Strong baseline comparison for main answer generation |
| `gemini-2.0-flash` | Google | Fast and cheap, good light-task alternative |
| `gpt-4o-mini` | OpenAI | OpenAI's light-tier equivalent to Haiku |

---

## Cost Control Plan

This plan covers two goals: (1) minimizing the tokens consumed by LLM calls, and (2) providing monitoring and visibility into token usage and cost so that the impact of optimizations can be measured over time.

### Background: What Drives Cost

The system makes LLM calls in three contexts, each with a distinct cost profile:

**Query pipeline (QueryService)** — one call per user query: a system prompt (base role + domain glossary + document abbreviations) plus a user message (retrieved chunks + question). The system prompt is rebuilt and re-sent from scratch on every query, even though its content is largely static within a session.

**Agent pipeline (AgentService)** — multiple calls per user query, up to `AGENT_MAX_TURNS` (default 5) tool-calling turns plus one synthesis call. On every turn, LiteLLM sends the full growing message history to the API. The system prompt is identical on every turn but is charged at full price each time. Tool results (retrieved chunk text, up to 15 chunks × ~600 tokens per call) accumulate in the message history and are re-sent on every subsequent turn. This is the highest-cost call pattern in the system.

**Ingestion pipeline (FigureExtractor)** — one vision call per image page and per complex table page during document ingestion. These calls use Haiku with image inputs and are billed against the same API budget. A 300-page SIP with 30 image pages and 10 complex table pages generates 40 Haiku vision calls per document ingestion.

Currently, **no token usage is measured, logged, or reported** anywhere in the system. All cost visibility work requires building the monitoring foundation first.

---

### Strategy 1: Prompt Caching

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
            "cache_control": {"type": "ephemeral", "ttl": 3600}
        }
    ]
}
```

**Cache TTL — two different windows by call site:**

Anthropic offers two TTLs: 5-minute (default, no `"ttl"` field) and 1-hour (`"ttl": 3600`). The right choice depends on the reuse pattern:

| Call site | TTL | Rationale |
|-----------|-----|-----------|
| `llm.py` — query flow and agent turns | **1-hour** | Lawyers ask questions spaced 5-20 minutes apart across a session; the cache must stay warm between questions |
| `figure_extractor.py` — vision extraction | **5-minute** | All pages in one ingestion job complete within 2-5 minutes; no need for the longer window |

Using 5-minute for ingestion also saves on write cost: Haiku 5-minute write is $1.25/MTok vs. $2.00/MTok for 1-hour (60% premium). Cache reads are 0.1× input rate regardless of TTL. Concretely: `{"type": "ephemeral"}` for ingestion (5-minute default), `{"type": "ephemeral", "ttl": 3600}` for the query flow.

---

### Strategy 2: Model Tier Discipline (Bug Fix)

The agent uses Haiku for all tool-calling turns and Sonnet only for the final synthesis. This is correct by design. However, there is a bug in the fallback path:

**Bug:** When Claude returns no `tool_calls` on the very first agent turn (i.e., it decides to answer immediately without calling any tools), the code returns that Haiku-generated text directly as the final answer. The lawyer receives a Haiku answer instead of a Sonnet answer.

**Fix (completed):** When the "no tool_calls" branch is hit at any turn, the code now forwards to Sonnet for synthesis instead of returning Haiku's content directly. In `query()` this means an additional `chat(model_tier="heavy", tools=None)` call. In `stream_query()` it delegates to `_sse_stream_final_answer(messages)` — the same path as `finish_research`. The added cost is negligible and identical to the normal `finish_research` path.

---

### Strategy 3: Figure/Table Extraction Restructuring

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

### Strategy 4: Phase 4 Entity Extraction Architecture

When Phase 4 Task 7 (entity extraction during ingestion) is implemented, it must be built with prompt caching from the start.

The entity extraction pattern is ideal for caching:
- **System message:** entity taxonomy content (`data/domain/entity_taxonomy.yaml`) + extraction instructions. The taxonomy is already ~4,000-5,000 tokens, comfortably exceeding Haiku's 2048-token threshold.
- **User message:** the chunk text to analyze (dynamic, unique per chunk)

A 300-page SIP produces 500+ chunks. With caching, the entity taxonomy system prompt is written to cache once and hit 499+ times — roughly 88% reduction on the system prompt portion of ingestion-time entity extraction.

**Rule for implementation:** Entity extraction calls must use a proper `system` role message (not embed instructions in the user message). The taxonomy YAML content must be injected into the system message before the `cache_control` marker. Do not follow the pre-fix `FigureExtractor` pattern of bundling instructions with dynamic content in a user message.

---

### Strategy 5: Cost Monitoring System

#### New module: `app/cost/`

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

#### Changes to `app/config.py`

Three new settings:

```python
show_cost: bool = False          # SHOW_COST=true — print cost summary per call to console
cost_log_path: str = "./data/logs/usage.jsonl"  # COST_LOG_PATH to override
show_cost_in_ui: bool = False    # SHOW_COST_IN_UI=true — surface cost + token badge in the UI
```

#### Changes to `app/query/llm.py`

All four call methods (`query`, `stream_query`, `chat`, `stream_chat`) need two changes:

1. **Prompt caching markup:** format the system message as a structured content block with `cache_control` (see Strategy 1 above)
2. **Usage capture:** after each `litellm.completion()` call, extract `response.usage` and call `cost_tracker.record()`. For streaming calls, pass `stream_options={"include_usage": True}` to LiteLLM so usage stats are included in the final streaming chunk. The `call_type` is inferred from the method and `model_tier` parameter: `query()` → `CALL_TYPE_QUERY`, `stream_query()` → `CALL_TYPE_STREAM_QUERY`, `chat(model_tier="light")` → `CALL_TYPE_AGENT_TURN`, `chat(model_tier="heavy")` / `stream_chat()` → `CALL_TYPE_AGENT_SYNTHESIS`. Note: `document_id` and `query_preview` fields are `None` in records written from `llm.py` — the LLM client layer does not have access to business context. These fields are populated only when callers with that context record directly.

#### Changes to `app/ingestion/figure_extractor.py`

`_extract_page_figures()` and `_extract_page_tables()` call `litellm.completion()` directly. After each call, extract `response.usage` and call `cost_tracker.record()` with `call_type="figure_extraction"` or `"table_extraction"`.

---

### Strategy 6: UI Cost + Token Usage Display

Surfaces per-query cost and token counts to the user as a small badge below each answer, controlled by `SHOW_COST_IN_UI` (default `false`).

#### Architecture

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

#### New data structure: `CallUsage` (in `app/query/llm.py`)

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

#### New API model: `UsageInfo` (in `app/models/schemas.py`)

```python
class UsageInfo(BaseModel):
    cost_usd: float
    prompt_tokens: int
    completion_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
```

`QueryResponse` and `AgentResponse` gain `usage: UsageInfo | None = None`.

#### Streaming path: `usage` SSE event

Emitted **after `sources_filter`, before `done`** (must precede `done` because `done` triggers the frontend's `AbortController`):

```
data: {"type": "usage", "cost_usd": 0.001234,
       "prompt_tokens": 1500, "completion_tokens": 200,
       "cache_read_tokens": 800, "cache_write_tokens": 0}
data: {"type": "done"}
```

Only emitted when `settings.show_cost_in_ui` is `True`.

#### Agent cost accumulation

`AgentService` resets `_total_usage: CallUsage = CallUsage()` at the start of each request. Usage is accumulated:
- After each tool-routing `chat()` call: `_total_usage += result.usage`
- After the final synthesis `chat()` (non-streaming): `_total_usage += final_result.usage`
- After the final synthesis `stream_chat()` (streaming): `_total_usage += self._llm_client.last_call_usage` (read after the generator loop exits)

The `_build_usage_info()` helper constructs `UsageInfo | None` from `_total_usage` at every `AgentResponse` return point.

#### Frontend

| File | Change |
|------|--------|
| `frontend/src/types/api.ts` | `UsageInfo` interface; `SseUsageEvent` type; `usage?` on `QueryResponse` + `AgentResponse` |
| `frontend/src/hooks/useConversation.ts` | `usage?` field on `Message`; `onUsage` callback |
| `frontend/src/api/streaming.ts` | `onUsage?` on `StreamCallbacks`; handles `usage` event |
| `frontend/src/components/conversation/MessageBubble.tsx` | Usage badge rendered after answer, before sources panel |

#### Badge display

```
$0.001234 · 1,500 in / 200 out · 800 cached
```

Cache read tokens are shown only when non-zero. Rendered in monospace to keep number columns stable.

---

### Implementation Order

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

### Price Table Reference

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
