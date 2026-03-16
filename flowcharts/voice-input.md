# Voice Input Architecture

How the browser mic button records speech and converts it to text using
Deepgram Nova-3. Audio streams **directly** from the browser to Deepgram —
our backend is not in the audio path.

---

## Overview

```mermaid
flowchart TD
    USER["User taps mic button\nVoiceMicButton.tsx"] --> TOKEN["GET /api/voice/token\n?document_id=... (optional scope)\nFastAPI · voice_api.py"]

    TOKEN --> DG_API["Deepgram Key Management API\nhttps://api.deepgram.com/v1\n/projects/{project_id}/keys\nscopes: usage:write, TTL: 30s"]
    DG_API --> TOK_RESP["Returns short-lived token\n+ keyterms list\n(static program vocab\n+ dynamic abbreviations)"]

    TOK_RESP --> WS["Browser opens WebSocket\nwss://api.deepgram.com/v1/listen\n?model=nova-3\n&keyterms=BART&keyterms=RPG...\nAuthorization: Token <short-lived-token>"]

    WS --> MIC["MediaRecorder\ncaptures mic audio\nstreams chunks via WS.send()"]
    MIC --> DG_STT["Deepgram Nova-3\nreal-time speech-to-text\nKeyterm Prompting boosts\nenvironmental law vocabulary"]

    DG_STT --> INTERIM["interim_results\n→ live caption while speaking"]
    DG_STT --> FINAL["is_final + speech_final\n→ finalized transcript segment"]

    FINAL --> APPEND["Append to transcript buffer\n(all final segments joined)"]

    USER -->|"Taps mic again (stop)"| STOP["WS close + MediaRecorder.stop()"]
    STOP --> INSERT["Full transcript inserted\ninto QueryBar textarea\n(appended to any existing text)"]
```

---

## Token Request — Backend Detail

```mermaid
flowchart TD
    A["GET /api/voice/token\noptional: document_id, bundle_id, document_ids"] --> CHECK{"VOICE_INPUT_ENABLED?"}
    CHECK -- No --> ERR["503 Service Unavailable"]
    CHECK -- Yes --> TOK["_create_deepgram_token()\nPOST Deepgram key mgmt API\nscopes=['usage:write']\nTTL=30s"]
    TOK --> PROG["_resolve_program()\nLook up bundle.program\nfor the given scope"]
    PROG --> KT["_assemble_keyterms(program, scope)"]

    subgraph Keyterms["Keyterm Assembly"]
        direction TB
        KT --> BASE["Load program keyterms\nquery/domain/programs/{program}/keyterms.yaml\n(static environmental law vocab:\nBART, NAAQS, RPG, FLM, Class I, etc.)"]
        BASE --> ABBREV_FETCH["Fetch dynamic abbreviations\nfrom PostgreSQL\nbased on scope"]

        ABBREV_FETCH --> SCOPE_LOGIC{"Scope?"}
        SCOPE_LOGIC -->|"bundle_id"| MASTER["Master document\nabbreviations only"]
        SCOPE_LOGIC -->|"document_id"| DOC_AB["Document abbreviations\n→ fallback to bundle master\nif empty (appendix)"]
        SCOPE_LOGIC -->|"document_ids"| MERGE["Merge all docs'\nabbreviations\n→ fallback to shared bundle master"]
        SCOPE_LOGIC -->|"no scope"| NONE["No dynamic abbreviations\nstatic base only"]

        MASTER & DOC_AB & MERGE & NONE --> PRIORITY["Sort by mishear-risk priority:\nTier 1: ALL-CAPS 2–6 chars (NGS, FCPP)\nTier 2: mixed-case 2–6 chars (dv)\nTier 3: longer terms\nWithin tier: shorter first\nCap at 100 (Deepgram limit)"]
    end

    PRIORITY --> RESP["VoiceTokenResponse\ntoken, expires_in, keyterms"]
```

---

## Why Browser-Direct WebSocket

Audio never flows through the ECS backend because:

- **Latency** — proxying audio through FastAPI adds a round-trip hop
- **Bandwidth** — raw PCM/WebM audio would consume significant ECS egress
- **Complexity** — no need to buffer/stream audio at the application layer

Deepgram's **short-lived token system** was designed for this pattern:
the backend mints a 30-second token that the browser uses to authenticate
the WebSocket directly. Once the connection is open, the session is unlimited;
the token's short TTL limits exposure if it leaks.

---

## Keyterm Prompting

Deepgram's **Keyterm Prompting** feature biases the Nova-3 speech-to-text
model toward specific vocabulary. Without it, words like "BART" are recognized
as the San Francisco transit system; "FLM" as "film"; "RPG" as the game genre.

Keyterms come from two sources assembled by `_assemble_keyterms()`:

| Source | Example terms | Loaded from |
|--------|--------------|-------------|
| **Static** (program vocab) | BART, Four-Factor, RPG, FLM, Class I, SIP, NAAQS | `query/domain/programs/{program}/keyterms.yaml` |
| **Dynamic** (document abbreviations) | NGS, FCPP, HREMD, PUNA, CEMS | PostgreSQL `documents.abbreviations` JSONB for scope |

Dynamic abbreviations are prioritized by **mishear risk** — short all-caps
strings (like `NGS`, `FCPP`) are highest risk because they sound like common
words, so they fill the 100-keyterm budget first.

---

## Frontend Component Flow

```mermaid
flowchart TD
    BUTTON["VoiceMicButton\n(in QueryBar)"] --> IDLE{"isRecording?"}

    IDLE -- No --> START["Tap: startRecording()\n1. GET /api/voice/token\n2. new WebSocket(deepgram URL + keyterms)\n3. new MediaRecorder(stream)\n4. stream audio chunks → WS"]
    START --> LIVE["Live caption shown\nbelow mic button\n(interim results)"]

    IDLE -- Yes --> STOP["Tap: stopRecording()\nMediaRecorder.stop()\nWS.close()"]
    STOP --> FINAL_T["Final transcript\n(all is_final segments)"]
    FINAL_T --> INSERT["onTranscript(text) callback\n→ QueryBar appends to textarea\n→ textarea focuses"]

    WS_ERR["WS error / 503"] --> ERR_STATE["isError=true\nshow error icon\nauto-clear after 3s"]
```

---

## Environment Variables

| Variable | Purpose |
|----------|---------|
| `DEEPGRAM_API_KEY` | Master API key for minting short-lived tokens (server-side only) |
| `DEEPGRAM_PROJECT_ID` | Deepgram project ID for key management and billing |
| `VOICE_INPUT_ENABLED` | Feature flag — `false` returns 503 and hides mic button in UI |

---

## Relevant Files

| File | Role |
|------|------|
| `query/api/voice_api.py` | `GET /api/voice/token` — token minting + keyterm assembly |
| `query/domain_context.py` | `format_keyterms(program)` — loads static vocabulary from keyterms.yaml |
| `query/domain/programs/{program}/keyterms.yaml` | Static environmental law vocabulary per program |
| `query/frontend/src/components/query/VoiceMicButton.tsx` | Mic button — WebSocket lifecycle, MediaRecorder, transcript state |
| `query/frontend/src/components/query/QueryBar.tsx` | Receives transcript via `onTranscript` callback, appends to textarea |
| `shared/config.py` | `deepgram_api_key`, `deepgram_project_id`, `voice_input_enabled` settings |
