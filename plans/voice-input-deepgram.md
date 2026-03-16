# Voice Input — Deepgram Nova-3 Streaming

## Context

Lawyers querying the app should be able to speak their queries rather than type them. Queries can be 6–7 sentences long, so real-time transcription with word-by-word feedback is strongly preferred over batch upload-and-wait. The feature must work in both the desktop and mobile layouts.

**Chosen approach: Deepgram Nova-3 streaming via WebSocket, with Keyterm Prompting for legal vocabulary.**

The browser opens a WebSocket directly to Deepgram (no audio proxied through our backend). The backend exposes a single lightweight endpoint that issues a short-lived Deepgram token and assembles the keyterm list — so the API key never reaches the client and the frontend owns no domain vocabulary logic.

---

## Why Deepgram Nova-3

Nova-3 is the current Deepgram streaming model (Nova-2 is legacy). Key reasons for choosing it over the field:

- **Fastest streaming latency** — ~150–200 ms to first partial result; ~300 ms end-to-end. No competitor matches this for a query-input use case where word-by-word feedback matters.
- **Best accuracy at this price point** — ~6.84% WER on English; explicitly designed for "high-stakes, regulated domains like medical and legal."
- **Keyterm Prompting** — up to 100 terms injected at request time (no pre-registration). Benchmarks show up to 625% improvement on domain-specific vocabulary. Replaces Nova-2's old numeric-intensifier `keywords` feature.
- **Cleanest browser-direct story** — 30-second TTL tokens + direct WebSocket to Deepgram is a documented, purpose-built pattern; no backend audio proxy needed.
- **Cost** — ~$0.46/hr. At ~150 audio-minutes/day (200 queries × 45 sec) this is approximately $35/month.

Runner-up evaluated: AssemblyAI Universal-Streaming. Slightly better entity recall cold (without boosting), but higher latency, session-duration billing is a gotcha for push-to-talk, and keyterms are a paid add-on.

---

## Architecture

```
Browser (QueryBar)
  │
  ├── GET /api/voice/token  ──►  query service  ──►  Deepgram REST API
  │         (authenticated)           returns { token, expires_in, keyterms }
  │
  └── WebSocket  ──────────────────────────────►  Deepgram Nova-3
        wss://api.deepgram.com/v1/listen           (real-time transcript)
        Authorization: Token <short-lived-token>
```

**Why the browser connects directly to Deepgram:** proxying audio through our backend would add latency, waste ECS bandwidth/compute, and complicate streaming. Deepgram supports short-lived tokens specifically for this browser-direct pattern.

---

## New Files

```
query/
└── api/
    └── voice_api.py          # GET /api/voice/token — issues Deepgram short-lived token + assembles keyterms

query/frontend/src/
├── hooks/
│   └── useVoiceInput.ts      # WebSocket + MediaRecorder state machine
└── components/query/
    └── VoiceMicButton.tsx    # Mic button UI (idle / recording / error states)
```

---

## Changes to Existing Files

| File | Change |
|------|--------|
| `shared/config.py` | Add `deepgram_api_key: str = ""`, `deepgram_project_id: str = ""`, and `voice_input_enabled: bool = False` |
| `query/main.py` | Register `voice_router` |
| `query/frontend/src/components/query/QueryBar.tsx` | Mount `VoiceMicButton`; wire transcript into query state |
| `query/frontend/src/api/client.ts` | Add `fetchVoiceToken(documentId?, bundleId?)` helper — returns `{ token, expires_in, keyterms }` |
| `.env.example` | Add `DEEPGRAM_API_KEY=`, `DEEPGRAM_PROJECT_ID=`, and `VOICE_INPUT_ENABLED=false` |

---

## Backend: `GET /api/voice/token`

**File:** `query/api/voice_api.py`

```
GET /api/voice/token?document_id=<uuid>&bundle_id=<uuid>
Authorization: Bearer <app-jwt>

Response 200:
{
  "token": "<deepgram-short-lived-token>",
  "expires_in": 30,
  "keyterms": ["BART", "SIP", "FLM", "NGS", ...]   // assembled by backend, passed to WebSocket
}

Response 503:
{ "detail": "Voice input not enabled" }   // VOICE_INPUT_ENABLED=false
```

- `document_id` and `bundle_id` are both optional — omit when no scope is selected
- Calls the Deepgram REST API to create a temporary key scoped to `usage:write` only
- Token TTL: 30 seconds — enough to open the WebSocket before it expires; once the WebSocket is open the session is unlimited
- Requires the standard app JWT (`require_auth` dependency) so anonymous users can't call it
- Returns 503 with a clear message when `VOICE_INPUT_ENABLED=false`
- **Assembles keyterm list** (see Keyterm Assembly below) and returns it alongside the token

The frontend builds the WebSocket URL from whatever keyterms the backend returns — it owns no vocabulary logic of its own.

**Deepgram token creation call (in `voice_api.py`):**
```python
POST https://api.deepgram.com/v1/projects/{project_id}/keys
Authorization: Token {DEEPGRAM_API_KEY}
{
  "comment": "voice-input-session",
  "scopes": ["usage:write"],
  "time_to_live_in_seconds": 30
}
```

> **Note:** The Deepgram project ID must also be stored in config as `deepgram_project_id: str = ""`.

---

## Keyterm Assembly

Keyterms are assembled by the backend in two layers and merged before the cap is applied. The frontend passes them through verbatim when opening the WebSocket.

**Nova-3 Keyterm Prompting** is contextual — there are no numeric boost weights. You pass a list of strings; the model uses them to bias recognition during inference. The old Nova-2 `keywords=BART:2` intensifier format does not apply to Nova-3.

**Total cap: 100 keyterms / 500 tokens** (Deepgram's documented limit). In practice, aim for ~40–50 terms: beyond that, marginal recognition gains are small and you want to keep the highest-value terms in scope.

### Layer 1 — Static base (always included)

Derived from `query/domain/glossary.yaml` terms and acronyms. Hardcoded in `voice_api.py`. These are the terms most likely to be misrecognized by a general-purpose ASR model: short acronyms, chemical formulas, and domain-specific compounds that sound like ordinary words.

| Term | Why included |
|------|-------------|
| `BART` | Sounds like a common name; without boosting, often transcribed as "bar" or "part" |
| `SIP` | Very short; transcribed as "sip" (the verb) without context |
| `FLM` | Uncommon 3-letter acronym |
| `RPG` | Shares pronunciation with "role-playing game" |
| `URP` | Uncommon acronym |
| `NOx` | Mixed case; transcribed as "knocks" or "Knox" |
| `SO2` | Chemical formula with digit |
| `PM2.5` | Alphanumeric; often transcribed as "PM 2.5" or "P.M. 2.5" |
| `EPA` | Very common but worth including given how frequently it appears |
| `NPS` | National Park Service; less well-known than EPA |
| `tpy` | Short abbreviation; could be misheard as "tippy" |
| `Q/d` | Written form of the ratio — paired with spoken form below |
| `Q over d` | Spoken form; Deepgram hears this, not "Q/d" |
| `Lbs/MMBtu` | Written form — paired with spoken form below |
| `pounds per MMBtu` | Spoken form; people say this, not "Lbs/MMBtu" |
| `tons per year` | Spoken form of tpy |
| `sulfur dioxide` | Full name of SO2; lawyers say both forms |
| `nitrogen oxides` | Full name of NOx; lawyers say both forms |
| `particulate matter` | Full name of PM2.5; lawyers say both forms |
| `Uniform rate of progress` | Full name of URP; commonly said in full |
| `glidepath` | Common informal term for the URP; single word, could be misrecognized |
| `Regional Haze` | Two-word domain phrase; "haze" alone loses the regulatory meaning |
| `Best Available Retrofit Technology` | Long form; reinforces BART |
| `Four-Factor Analysis` | Domain-specific compound |
| `Class I area` | "Class One area" is an alternate pronunciation that splits the numeral |
| `reasonable progress goal` | Multi-word; low mishear risk but worth including |
| `State Implementation Plan` | Long form; reinforces SIP |
| `visibility impairment` | Domain phrase |
| `long-term strategy` | Regulatory term of art |
| `deciview` | Uncommon unit; transcribed as "deci view" or "decisive" |
| `Federal Land Manager` | Long form; reinforces FLM |

Static base uses ~31 slots. Remaining ~69 slots are available for dynamic keyterms.

**Removed from earlier draft** (lawyer review): NAAQS, BACT, LAER, RACT, PSD, NSR, PM10 — either sounds like common words with enough context or not primary Regional Haze vocabulary.

### Layer 2 — Dynamic (document/bundle scope)

When a `document_id` or `bundle_id` is provided, the backend fetches the extracted abbreviation glossary from PostgreSQL (the master document's abbreviation table for bundles, the document's own glossary for a single doc).

**Prioritization within remaining slots:**

1. **All-caps acronyms, 2–6 characters** — highest mishear risk (e.g., `NGS`, `FCPP`, `CEMS`, `SJVUAPCD`)
2. **Mixed-case short forms, 2–6 characters** — moderate risk (e.g., `dv`)
3. **Proper-noun facility names / place names** — lower risk but valuable for accurate citation (e.g., `Navajo Generating Station`)

Any term already in the static base is skipped. If more candidates exist than available slots, take by priority tier; within a tier, prefer shorter strings (more likely to be misrecognized without a hint).

### Deepgram WebSocket Parameters

```
wss://api.deepgram.com/v1/listen
  ?model=nova-3
  &language=en-US
  &punctuate=true
  &smart_format=true
  &utterance_end_ms=1000     // ms of silence before Deepgram declares utterance end
  &interim_results=true      // stream partial transcripts as user speaks
  &keyterm=BART              // one &keyterm= per entry, from token response
  &keyterm=SIP
  &keyterm=FLM
  &keyterm=...
```

**`utterance_end_ms=1000`**: Nova-3 uses `utterance_end_ms` (not `endpointing` from Nova-2) to declare the end of an utterance. 1000 ms (1 second of silence) prevents premature cutoff mid-sentence while remaining responsive. The `UtteranceEnd` event is emitted when this threshold is crossed and triggers auto-stop in the hook. Tune if users find it cuts off too early or waits too long.

> **Nova-2 → Nova-3 migration note:** The old `endpointing` parameter and the `keywords=term:boost` numeric-intensifier format are both Nova-2 features and do not apply to Nova-3. Use `utterance_end_ms` and `keyterm` respectively.

---

## Device & Permission Handling

### No microphone detected (desktop)

A desktop machine with no audio input device (or a disabled one) will throw `NotFoundError` from `getUserMedia`. This is distinct from a permission denial and needs a specific error message. The hook maps `getUserMedia` errors to user-facing strings before calling `onError`:

| `getUserMedia` error | User-facing message |
|----------------------|---------------------|
| `NotFoundError` | "No microphone found. Please connect a microphone and try again." |
| `NotAllowedError` / `PermissionDeniedError` | "Microphone access was denied. Please allow microphone access in your browser settings." |
| `NotReadableError` | "Your microphone is in use by another application." |
| Anything else | "Microphone unavailable. Please check your audio settings." |

The `VoiceMicButton` displays these via the `error` state tooltip. No device picker is needed — the OS default microphone is always used, and users who need to switch do so in OS or browser settings.

### Mobile permissions

- The permission prompt fires automatically on the first mic button tap (a user gesture), so `getUserMedia` is always allowed to prompt.
- After the first grant, permission is remembered per domain — no repeated prompts.
- The `NotAllowedError` path handles the case where the user denies the prompt.

### iOS Safari compatibility

- `MediaRecorder` requires **iOS 14.3 or later**. Earlier versions will throw on `new MediaRecorder(stream)`.
- Safari prefers AAC/MP4 rather than the WebM/Opus codec Chrome uses. The Deepgram JS SDK handles codec negotiation automatically — this is one of the reasons to use the SDK rather than constructing the WebSocket URL by hand.
- Add a `MediaRecorder` feature-detection guard at the top of `start()`:
  ```typescript
  if (typeof MediaRecorder === 'undefined') {
    onError('Voice input is not supported in this browser. Please update to iOS 14.3 or later.')
    return
  }
  ```

### Device selection (backlog)

No device picker in the initial implementation — the OS default is the right choice for almost all users. If lawyers request the ability to choose between multiple audio inputs (e.g., laptop mic vs. headset), it can be added later using `navigator.mediaDevices.enumerateDevices()` with a `deviceId` constraint in `getUserMedia`.

---

## Frontend: `useVoiceInput` Hook

**File:** `query/frontend/src/hooks/useVoiceInput.ts`

Manages the full lifecycle: token fetch → WebSocket open → MediaRecorder streaming → transcript delivery → cleanup.

### States

```typescript
type VoiceState =
  | 'idle'          // mic button shows, not recording
  | 'requesting'    // fetching token from backend
  | 'recording'     // WebSocket open, mic active, transcript streaming in
  | 'error'         // mic permission denied, no device, browser unsupported, etc.
```

### Interface

```typescript
interface UseVoiceInputOptions {
  documentId?: string                           // current scope — passed to token endpoint
  bundleId?: string                             // current scope — passed to token endpoint
  onInterimTranscript: (text: string) => void   // called on each partial result
  onFinalTranscript: (text: string) => void     // called when utterance is complete
  onError: (message: string) => void
}

interface UseVoiceInputResult {
  state: VoiceState
  start: () => Promise<void>
  stop: () => void
}
```

### Behaviour

- `start()`: checks `MediaRecorder` availability → requests mic permission → fetches token + keyterms → opens WebSocket → starts `MediaRecorder` streaming PCM audio
- `getUserMedia` errors mapped to user-facing messages (see Device & Permission Handling above)
- Deepgram `is_final: false` events → call `onInterimTranscript` (shown grayed-out in textarea)
- Deepgram `is_final: true` events → call `onFinalTranscript` (replaces/appends to confirmed text)
- `stop()`: closes WebSocket → stops MediaRecorder → releases mic
- Auto-stops on `UtteranceEnd` event (silence ≥ `utterance_end_ms`) — user doesn't need to click stop
- Errors: any failure → transition to `'error'` state with mapped message
- Cleanup: `useEffect` return closes WebSocket and releases mic on unmount

### Transcript accumulation

The hook accumulates confirmed sentences across `is_final` events. This matters for multi-sentence queries where Deepgram sends several `is_final` packets. The final string delivered to `onFinalTranscript` is the full accumulated transcript, not just the last sentence.

---

## Frontend: `VoiceMicButton` Component

**File:** `query/frontend/src/components/query/VoiceMicButton.tsx`

A single button that sits in the button column of `QueryBar`, above the send/stop button.

### Visual states

| State | Appearance |
|-------|-----------|
| `idle` | Microphone icon, slate-400, same size/style as other toolbar buttons |
| `requesting` | Spinner, slate-400 |
| `recording` | Microphone icon, red background, pulsing ring animation |
| `error` | Microphone-slash icon, amber-500, tooltip with error message |

### Props

```typescript
interface VoiceMicButtonProps {
  state: VoiceState
  onStart: () => void
  onStop: () => void
  disabled?: boolean   // true when isQuerying (query in flight)
}
```

---

## Changes to `QueryBar.tsx`

1. Import `useVoiceInput` and `VoiceMicButton`
2. Add `voiceEnabled` prop (passed from `App.tsx` — read from `VITE_VOICE_INPUT_ENABLED` env var at build time, same pattern as other feature flags)
3. Wire `useVoiceInput`:
   - Pass the current `documentId` / `bundleId` scope so `fetchVoiceToken` can send them to the backend
   - `onInterimTranscript`: set query text with a `[recording]` visual indicator (italic/grayed overlay on the textarea — the overlay div already exists for @mention highlighting; extend it)
   - `onFinalTranscript`: set query text as confirmed, clear interim indicator
4. Mount `VoiceMicButton` in the button column, above the send/stop button
5. `VoiceMicButton` is hidden when `!voiceEnabled` — no layout shift

### Mobile layout

The button column is `flex-col items-end justify-end gap-1 self-end`. Adding `VoiceMicButton` above the send button is a one-liner — it stacks naturally. No `MobileLayout` changes needed since `QueryBar` renders identically in both layouts (only the scope badge + tier selector row changes with the `mobile` prop, which this doesn't touch).

---

## Feature Flag

Controlled by these env vars:

| Env var | Where set | Purpose |
|---------|-----------|---------|
| `DEEPGRAM_API_KEY` | `.env` / ECS secrets | Backend API calls |
| `DEEPGRAM_PROJECT_ID` | `.env` / ECS task def | Needed to create short-lived keys |
| `VOICE_INPUT_ENABLED` | `.env` / ECS task def | Backend gate (`/api/voice/token` returns 503 when false) |
| `VITE_VOICE_INPUT_ENABLED` | Frontend build env | Hides mic button entirely (no UI impact when off) |

Setting `VOICE_INPUT_ENABLED=false` (or omitting the Deepgram keys) makes the feature completely inert — no API calls, no UI.

---

## Config Changes (`shared/config.py`)

```python
# ── Voice Input ───────────────────────────────────────────────────────────────
# Deepgram Nova-3 streaming for voice query input.
# VOICE_INPUT_ENABLED=true also requires DEEPGRAM_API_KEY and DEEPGRAM_PROJECT_ID.
voice_input_enabled: bool = False
deepgram_api_key: str = ""
deepgram_project_id: str = ""
```

---

## Implementation Order

1. **Backend** — `shared/config.py` additions → `query/api/voice_api.py` → register router in `query/main.py`
2. **Frontend hook** — `useVoiceInput.ts` (pure logic, no UI dependency)
3. **Frontend component** — `VoiceMicButton.tsx`
4. **Wire up** — `QueryBar.tsx` changes
5. **Tests** — see below
6. **Env / deployment** — `.env.example`, ECS task def, GitHub Actions secrets

---

## Tests

### Backend (`tests/test_voice_api.py`)

- `GET /api/voice/token` returns 503 when `VOICE_INPUT_ENABLED=false`
- `GET /api/voice/token` returns 401 without a valid JWT
- `GET /api/voice/token` returns `{ token, expires_in, keyterms }` when enabled (mock Deepgram HTTP call)
- `keyterms` includes static base terms regardless of scope params
- `keyterms` includes document abbreviations when `document_id` is provided (mock DB call)
- Dynamic terms already in static base are not duplicated in `keyterms`
- Deepgram HTTP error → returns 502 with clear message

### Frontend (`tests/` or co-located — follow project convention)

- `useVoiceInput`: state transitions (idle → requesting → recording → idle) with mocked WebSocket and MediaRecorder
- `useVoiceInput`: interim transcript accumulation across multiple `is_final` events
- `useVoiceInput`: auto-stop on `UtteranceEnd` event
- `useVoiceInput`: `NotFoundError` → correct "no microphone" message
- `useVoiceInput`: `NotAllowedError` → correct "permission denied" message
- `useVoiceInput`: `MediaRecorder` undefined → correct "browser unsupported" message
- `VoiceMicButton`: renders correct icon per state
- `QueryBar`: mic button hidden when `voiceEnabled=false`

---

## Open Questions

1. **Append vs replace**: when the user is in mid-conversation (query bar has existing text), does voice append to it or replace it? Likely replace — the bar is cleared after each send anyway. Confirm before implementing.
2. **Auto-send on utterance end?** Almost certainly no — users must review first, especially for legal queries. Keep manual submit.
3. **Keyterm list completeness**: the static base covers common Regional Haze terms. The lawyer should be consulted to add facility names and state-specific terms (e.g. "Navajo Generating Station", "Four Corners Power Plant") as the known document set grows. These could move into `glossary.yaml` as a `voice_keyterm: true` flag rather than being hardcoded in `voice_api.py`.
