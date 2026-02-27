# SIP Document Analyzer: Guardrails Plan

## Overview

Guardrails are system-level messages and policies that protect the user from misinterpretation and legal liability. They are distinct from the Engagement Engine — they are never decorative, never rotated, and must always be surfaced when triggered regardless of what the engagement layer is doing.

This is a brainstorm seed. The framework (triggers, display behavior, persistence) needs to be defined before content is finalized.

---

## Core Policy

**Strict Rule:** Guardrail messages are never "shuffled out" in favor of engagement content (status logs, humor, facts). When a guardrail condition is active, it takes priority and is pinned in place.

---

## Open Framework Questions

- Which guardrails are always shown (persistent footer disclaimer) vs. conditionally triggered?
- What are the specific trigger conditions for each message — query type, confidence threshold, document complexity?
- How does a guardrail interact with streaming output — displayed above the answer, below, inline?
- Is there a single canonical disclaimer shown on every response, or multiple context-specific ones?
- Should guardrails be dismissible by the user, or permanently visible?

---

## Formatting

Guardrails should be visually distinct from engagement content — never mistaken for flavor text.

| Category | Style |
| :--- | :--- |
| `system_guardrail` | `font-bold text-red-600`, `⚠️` prefix, weight 800 |

---

## Content Seeds (from brainstorm — triggers and final wording TBD)

### During Tool Calls / Processing
- "Query complexity exceeds system limits. Please rephrase your query in a clear, concise structure."
- "System is identifying citations. Verify all output against official government records."

### During Streaming Synthesis
- "I cannot provide legal advice. This summary is for research assistance only."
- "This output represents an automated synthesis of the uploaded dataset."
- "AI-generated summary provided for document navigation. Consult the full text for legal filings."
- "Summary focuses on primary regulatory drivers; verify sub-regulations in appendices."
- "Technical density detected. Verify results against the current EPA database."
- "Data derived strictly from the provided administrative record and related CFR citations."
- "This summary requires manual attorney-led cross-examination for absolute accuracy."
- "Source material contains complex table formatting; verify structural accuracy."
- "System is filtering for high-confidence citations."
- "Summary based on the most statistically relevant document clusters."
