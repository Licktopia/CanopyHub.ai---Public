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

## Domain Reference

Domain expertise is encoded across four layers — no fine-tuning required. Claude already has substantial environmental law knowledge from training; the prompt layer activates and focuses it. This is cheaper, faster to iterate, and easier to maintain than model training.

For the full prompt architecture, tier-specific design, and per-program overrides, see [docs/prompt_architecture.md](docs/prompt_architecture.md).

| Layer | What | Location |
|---|---|---|
| **System Prompts** | Per-tier, per-program agent instructions enforcing citation behavior | `query/domain/programs/{global,regional_haze,naaqs}/agent_system_prompt_*.txt` |
| **Domain Glossary** | Regulatory terms (BART, RPG, URP, etc.) + per-document abbreviations | `query/domain/programs/*/glossary.yaml` + extracted at ingestion |
| **Query Templates** | Structured extraction patterns for common SIP analyses | `query/templates.py` |
| **Entity Taxonomy** | 12 entity types extracted at ingestion, powering `list_entities` tool | `ingestion/domain/programs/*/entity_taxonomy.yaml` |

### Entity Taxonomy

Defined in `ingestion/domain/programs/global/entity_taxonomy.yaml` (+ per-program overrides). Refine with the lawyer — they know which entity types appear in practice and which matter most.

| Entity Type | Description | Examples |
|---|---|---|
| **Facilities / Emission Sources** | Named industrial facilities subject to analysis or regulation | Huntington Power Equip LLC, AES Shady Point |
| **Class I Areas** | Designated wilderness areas, national parks with special visibility protection | Caney Creek Wilderness, Guadalupe Mountains NP |
| **Geographic Locations** | States, counties, cities | Arkansas, Sebastian County |
| **Air Quality Regions** | AQCRs and airsheds | Central States Air Quality Study region |
| **Pollutants** | Named air pollutants | SO2, NOx, PM2.5, VOC, ammonia |
| **Agencies** | Regulatory agencies and Federal Land Managers | EPA Region 6, ADEQ, U.S. Forest Service |
| **Regulatory Programs** | Named programs or requirements | BART, Four-Factor Analysis, Reasonable Progress |
| **Source Categories** | Industry/equipment types | Electric generating units, cement kilns |
| **Visibility Metrics** | Quantitative visibility measures | deciviews, light extinction |
| **Implementation Periods** | Planning periods and milestone years | 2018-2028 planning period, 2064 goal year |
| **Monitoring Networks** | Air quality monitoring infrastructure | IMPROVE network, CASTNET |
| **Control Technologies** | Emission control equipment | SCR, SNCR, fabric filter, low-NOx burners |

Entity metadata is stored at both the document level (aggregated index) and chunk level (per-chunk tags), and exposed via the agent's `list_entities` tool. See [docs/document-ingestion-pipeline.md](docs/document-ingestion-pipeline.md) for details.

---

## Documentation

Detailed architecture docs live in `docs/`:

| Document | Coverage |
|---|---|
| [agentic-query-loop.md](docs/agentic-query-loop.md) | Agent tool-calling loop, 8 tools, turn management |
| [analytics-dashboard.md](docs/analytics-dashboard.md) | Internal dashboard: pages, API endpoints, Langfuse integration |
| [auth-flow.md](docs/auth-flow.md) | AWS Cognito auth, JWT validation, auto-provisioning |
| [aws-architecture.md](docs/aws-architecture.md) | ECS deployment, ALB routing, CI/CD |
| [bundle-query-scoping.md](docs/bundle-query-scoping.md) | Bundle model, query scoping, document membership |
| [bundle-versioning-flowchart.md](docs/bundle-versioning-flowchart.md) | Immutable bundles, version promotion, superseding |
| [celery-redis-flow.md](docs/celery-redis-flow.md) | Background ingestion jobs, worker architecture |
| [document-ingestion-pipeline.md](docs/document-ingestion-pipeline.md) | PDF/Excel parsing, chunking, vision pipeline, entity extraction |
| [engagement-bar.md](docs/engagement-bar.md) | Engagement bar phases, content pools, rotation system |
| [hybrid-retrieval-pipeline.md](docs/hybrid-retrieval-pipeline.md) | Vector + FTS search, RRF fusion, reranking |
| [observability.md](docs/observability.md) | Langfuse tracing, PostgreSQL analytics tables, cost tracking |
| [privacy-and-data-security.md](docs/privacy-and-data-security.md) | Soft-delete, encryption, data retention |
| [prompt_architecture.md](docs/prompt_architecture.md) | Per-tier prompts, per-program overrides, runtime fragments |
| [quality-tier-decision.md](docs/quality-tier-decision.md) | Deep/Analytical/Focused/Quick tier design and tradeoffs |
| [query-frontend.md](docs/query-frontend.md) | Desktop/mobile layouts, PDF viewer, conversation UI |
| [voice-input.md](docs/voice-input.md) | Deepgram Nova-3 transcription, voice input UI |

---

## Future Work

### Production Environment

Support continuous development by having a stable production environment separate from staging.

The main constraint is that re-ingesting documents in each environment is expensive. Two viable approaches:

- **DB snapshot promotion** — take a point-in-time snapshot of the prod DB and restore it into staging when needed. Staging is fully isolated but starts from real data; no re-embedding required.
- **Small representative corpus** — maintain one or two small documents permanently ingested in staging for day-to-day feature development. Full real-data testing done against prod snapshots as needed.

The migration risk (staging schema changes affecting prod) means pointing staging at a live prod DB replica is not recommended.

### Logging & Dynamic Monitoring

Automated error detection and diagnosis using CloudWatch logs and Claude Code. See [plans/logging_and_dynamic_monitoring.md](plans/logging_and_dynamic_monitoring.md) for the full plan.

Two complementary systems:
1. **Automated Log Monitor** — GitHub Actions watches staging/prod CloudWatch logs every 15 min, detects errors, uses Claude Code to diagnose and open fix PRs, notifies Slack
2. **Interactive Log Viewer** — Claude Code slash commands for querying logs on-demand from the terminal

### MCP Server Integration

Expose the document analysis system as an MCP (Model Context Protocol) server, so it can be used as a tool inside Claude Desktop, Claude Code, or any MCP-compatible AI client. The lawyer could query documents directly from Claude Desktop without switching to the web app.

The existing agent tools (`query_documents`, `list_documents`, `list_entities`, `get_document_sections`, etc.) map directly to MCP tool definitions — MCP is an interface layer, not a rewrite.
