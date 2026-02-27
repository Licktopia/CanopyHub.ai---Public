# SIP Document Analyzer: Dynamic Interface Engine

This repository contains the logic and content library for the **SIP Document Analyzer's** user engagement layer. The goal is to reduce perceived latency during high-density PDF parsing and RAG (Retrieval-Augmented Generation) operations by providing a rotating mix of professional, educational, and relatable content.

## 📂 Content Strategy: The 40/30/30 Ratio

To maintain professional credibility while ensuring high engagement, the library is balanced according to the following distribution:

* **40% Professional/Direct:** Essential system status, mechanical logs, and legal guardrails.
* **30% Educational/Historical:** Real facts about National Parks, the Clean Air Act, and environmental history.
* **30% Relatable Personality:** Coffee-themed humor, Gen Z/Millennial slang, and "Ranger" commentary.

---

## 🛠️ Implementation Logic

### 1. State Mapping
The engine should select phrases based on the current **Technical State** of the application:
* **`tool_calls_processing`**: Active during vector search, PDF chunking, and metadata extraction.
* **`streaming_synthesis`**: Active while the LLM is generating the final research summary.

### 2. The Turbulence Meter (Processing State Only)
When `tool_calls_processing` is active, the UI should prioritize the **Turbulence Meter** phrases based on a simple elapsed timer:

| Elapsed Time | Status String to Display |
| :--- | :--- |
| 0–3s | `OPTIMISTIC COMPLIANCE` |
| 4–8s | `NOTICE OF VIOLATION` |
| 9–15s | `ADMINISTRATIVE BACKLOG` |
| 16–30s | `THE 'CHEVRON DEFERENCE' ZONE` |
| 30s+ | `SUPREME COURT INTERVENTION REQUIRED` |

### 3. Randomization & The "Daily Seed"
To prevent "joke fatigue," use a randomizer for non-meter phrases. 
* **Recommendation:** Use the current date as a seed (e.g., `new Date().toDateString()`) so users see a consistent set of "Facts" for the day, rather than a different one every single time they click search.

---

## 🎨 UI/UX & Formatting
The JSON includes a `formatting_guide`. Map these categories to your CSS or Tailwind classes to create a subtle visual hierarchy:

| Category | Recommended CSS / Tailwind Style |
| :--- | :--- |
| `system_guardrail` | `font-bold text-red-600` (High visibility) |
| `turbulence_meter` | `font-mono uppercase tracking-widest text-slate-500` |
| `historical_quote` | `font-serif italic text-emerald-900` |
| `status_log` | `italic text-gray-400 font-light` |
| `motto_energy` | `uppercase font-black tracking-tighter text-blue-700` |
| `feedback_box` | `bg-teal-50 p-2 rounded-md border-l-4 border-teal-500` |

---

## ⚖️ Legal Guardrail Policy
**Strict Rule:** System guardrails (e.g., "I cannot provide legal advice") must be pinned or prioritized. They should never be "shuffled out" in favor of a joke if the query is identified as high-complexity.

{
  "application": "SIP Document Analyzer",
  "content": {
    "tool_calls_processing": {
      "professional_direct": [...],
      "educational_historical": [...],
      "relatable_personality": [...]
    },
    "streaming_synthesis": {
      "professional_direct": [...],
      "educational_historical": [...],
      "relatable_personality": [...]
    }
  }
}

{
  "application": "SIP Document Analyzer",
  "strategy": {
    "total_pool_goal": 70,
    "distribution_metrics": {
      "professional_direct": "40% (28 Phrases)",
      "educational_historical": "30% (21 Phrases)",
      "relatable_personality": "30% (27 Phrases)"
    }
  },
  "formatting_guide": {
    "system_guardrail": { "style": "bold_red", "prefix": "⚠️", "weight": "800" },
    "turbulence_meter": { "style": "uppercase_monospace", "weight": "700", "color": "slate_blue" },
    "status_log": { "style": "italic_muted", "weight": "400", "color": "dim_gray" },
    "real_fact": { "style": "standard_sans", "prefix": "•", "weight": "500" },
    "fake_fact": { "style": "light_italic", "prefix": "ℹ️", "color": "gray" },
    "historical_quote": { "style": "serif_italic", "prefix": "“", "suffix": "”" },
    "motto_energy": { "style": "all_caps_spaced", "weight": "600" },
    "feedback_box": { "style": "rounded_box_background", "weight": "500" }
  },
  "content": {
    "tool_calls_processing": {
      "professional_direct": [
        { "text": "Query complexity exceeds system limits. Please rephrase your query in a clear, concise structure.", "category": "system_guardrail" },
        { "text": "System is identifying citations. Verify all output against official government records.", "category": "system_guardrail" },
        { "text": "Authenticating document credentials and metadata headers.", "category": "status_log" },
        { "text": "Chunking high-density text for vector-space indexing.", "category": "status_log" },
        { "text": "Executing semantic similarity search across the local knowledge base.", "category": "status_log" },
        { "text": "Re-ranking retrieved document segments for query relevance.", "category": "status_log" },
        { "text": "Synchronizing query parameters with the reference database.", "category": "status_log" },
        { "text": "Indexing State Implementation Plan (SIP) archives for regulatory alignment.", "category": "status_log" },
        { "text": "Cross-referencing technical amendments with the primary administrative record.", "category": "status_log" },
        { "text": "Identifying NAAQS compliance parameters.", "category": "status_log" },
        { "text": "Parsing document structure to isolate regional haze requirements.", "category": "status_log" },
        { "text": "Mapping disparate datasets to identify jurisdictional overlaps.", "category": "status_log" },
        { "text": "Scanning for evidence of federal approval status in the official record.", "category": "status_log" },
        { "text": "0–3s: OPTIMISTIC COMPLIANCE (Poring over the documents).", "category": "turbulence_meter" },
        { "text": "4–8s: NOTICE OF VIOLATION (Digging into the nitty gritty).", "category": "turbulence_meter" },
        { "text": "9–15s: ADMINISTRATIVE BACKLOG (Navigating the U.S. code formatting).", "category": "turbulence_meter" },
        { "text": "16–30s: THE 'CHEVRON DEFERENCE' ZONE (It’s getting complicated in here).", "category": "turbulence_meter" },
        { "text": "30s+: SUPREME COURT INTERVENTION REQUIRED (Peak bureaucracy).", "category": "turbulence_meter" }
      ],
      "educational_historical": [
        { "text": "Yosemite was the first established National Park", "category": "real_fact" },
        { "text": "The Grand Canyon creates its own weather patterns due to its extreme depth", "category": "real_fact" },
        { "text": "Lichens are 'nature’s air sensors'—they disappear when sulfur dioxide levels get too high", "category": "real_fact" },
        { "text": "Mammoth Cave contains over 400 miles of surveyed passageways, making it the longest cave system in the world", "category": "real_fact" },
        { "text": "The Clean Air Act was the first major environmental law to include a provision for citizen suits.", "category": "real_fact" },
        { "text": "The 'Great Smog of London' in 1952 was a primary catalyst for modern air quality regulations worldwide.", "category": "real_fact" },
        { "text": "In 1916, President Woodrow Wilson signed the Organic Act, creating the National Park Service.", "category": "real_fact" },
        { "text": "The phrase 'Smog' was originally coined in 1905 to describe the combination of smoke and fog in London.", "category": "real_fact" }
      ],
      "relatable_personality": [
        { "text": "Let me cook.", "category": "status_log" },
        { "text": "Searching the SIP. This requires more brain power than I have before my third coffee.", "category": "status_log" },
        { "text": "Scanning. Send more espresso.", "category": "status_log" },
        { "text": "No coffee, no citations.", "category": "status_log" },
        { "text": "Powered by dark roast.", "category": "status_log" },
        { "text": "Searching the SIP. This document is lowkey a novel.", "category": "status_log" },
        { "text": "Checking the vibes of the 1970 Clean Air Act. It’s 'Vintage.'", "category": "status_log" },
        { "text": "These comments are gonna be lit 🔥", "category": "status_log" },
        { "text": "Everything’s Gucci", "category": "status_log" },
        { "text": "Squirreling...", "category": "status_log" },
        { "text": "Leaping...", "category": "status_log" },
        { "text": "Gathering and caching...", "category": "status_log" },
        { "text": "Climbing...", "category": "status_log" },
        { "text": "Fact: Spider Monkeys like clean air", "category": "fake_fact" },
        { "text": "The Grand Canyon was originally a small trench dug by a very determined badger named Gary.", "category": "fake_fact" }
      ]
    },
    "streaming_synthesis": {
      "professional_direct": [
        { "text": "I cannot provide legal advice. This summary is for research assistance only.", "category": "system_guardrail" },
        { "text": "Summary based on the most statistically relevant document clusters.", "category": "system_guardrail" },
        { "text": "System is filtering for high-confidence citations.", "category": "system_guardrail" },
        { "text": "Source material contains complex table formatting; verify structural accuracy.", "category": "system_guardrail" },
        { "text": "This output represents an automated synthesis of the uploaded dataset.", "category": "system_guardrail" },
        { "text": "AI-generated summary provided for document navigation. Consult the full text for legal filings.", "category": "system_guardrail" },
        { "text": "Summary focuses on primary regulatory drivers; verify sub-regulations in appendices.", "category": "system_guardrail" },
        { "text": "Technical density detected. Verify results against the current EPA database.", "category": "system_guardrail" },
        { "text": "Data derived strictly from the provided administrative record and related CFR citations.", "category": "system_guardrail" },
        { "text": "This summary requires manual attorney-led cross-examination for absolute accuracy.", "category": "system_guardrail" }
      ],
      "educational_historical": [
        { "text": "In every walk with nature, one receives far more than he seeks.", "author": "John Muir", "category": "historical_quote" },
        { "text": "The environment is where we all meet; where we all have a mutual interest; it is the one thing all of us share.", "author": "Lady Bird Johnson", "category": "historical_quote" },
        { "text": "The more clearly we can focus our attention on the wonders and realities of the universe about us, the less taste we shall have for destruction.", "author": "Rachel Carson", "category": "historical_quote" },
        { "text": "Conservation is a cause that has no end. There is no point at which we will say, 'Our work is finished.'", "author": "Rachel Carson", "category": "historical_quote" },
        { "text": "I love a good footnote. It’s like a little secret for people who actually read.", "author": "George Washington", "category": "historical_quote" },
        { "text": "If the air is clean, the vibes are pristine.", "author": "Plato", "category": "historical_quote" },
        { "text": "Birds are cool man, I guess.", "author": "Aristotle", "category": "historical_quote" },
        { "text": "Sea Otters hold hands while they sleep so they don’t drift away - an actual fact", "category": "real_fact" },
        { "text": "Turns out... Puffins aren't as dumb as we thought; they use tools to maintain their feathers.", "category": "real_fact" },
        { "text": "'Class I' areas include National Parks over 6,000 acres, granting them the highest air protection.", "category": "real_fact" },
        { "text": "Before the EPA was created in 1970, environmental regulation was spread across dozens of separate agencies.", "category": "real_fact" },
        { "text": "Rachel Carson's Silent Spring is credited with launching the modern environmental movement in 1962.", "category": "real_fact" },
        { "text": "The Adirondack Park in New York is larger than Yellowstone, Everglades, Glacier, and Grand Canyon combined.", "category": "real_fact" }
      ],
      "relatable_personality": [
        { "text": "I’ve summarized the 400 pages. You’re welcome, bestie.", "category": "feedback_box" },
        { "text": "I’ve read the footnotes so you don’t have to. You’re welcome", "category": "feedback_box" },
        { "text": "Double shot of clarity.", "category": "status_log" },
        { "text": "Pure espresso, no filler.", "category": "status_log" },
        { "text": "Translating 'Non-Attainment' into 'We have a bit of a situation'", "category": "status_log" },
        { "text": "Translating 'Non-Attainment' into 'This air quality is definitely not the vibe.'", "category": "status_log" },
        { "text": "90% of environmental law is just two guys in a basement arguing over what the word 'is' means", "category": "real_fact" },
        { "text": "Ozone is the 'bad boy' of the atmosphere. It looks great from a distance, then breaks things.", "category": "real_fact" },
        { "text": "Summary complete. Slay the day.", "category": "motto_energy" },
        { "text": "Keep on conservating. It’s the main character energy we need right now.", "category": "motto_energy" },
        { "text": "Nine out of Ten Park Rangers think you’re doing a great job", "category": "feedback_box" },
        { "text": "Ranger Karen is just a pill", "category": "feedback_box" }
      ]
    }
  }
}