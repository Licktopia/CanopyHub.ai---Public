# Plan: Excel Spreadsheet Ingestion

**Branch:** `feat/excel-ingestion`
**Status:** Planning
**Scope:** New file type support for `.xlsx` files. Plugs into the existing ingestion pipeline — no changes to the query service, retrieval, or LLM layers.

---

## Background

The lawyer needs to query complex analytical Excel workbooks that accompany EPA SIP dockets. The reference file investigated during planning is:

**`EPA-R09-OAR-2025-0152-0004_attachment_5.xlsx`** — Hawaii RPG Replication Workbook

This is a forensic analytical workbook created by an EPA expert who reverse-engineered and validated Hawaii DOH's Reasonable Progress Goals (RPG) calculation from the Hawaii Regional Haze SIP submission. It contains:

- A **6-step formula chain** reconstructing Hawaii's RPG methodology with annotated formula derivations
- **Scenario comparisons** — same calculation run with two different volcano SO₂ assumptions (1,812,639 vs 2,089,368 TPY)
- **Discrepancy flags** — analyst notes where the plan's published values don't match formula results (e.g., "Plan table has 6.5099 instead of 6.5103"; "Plan has 2916 but sum is 2927")
- **Per-facility control measures table** — 30+ emission units across Kahului, Kanoelehua-Hill, Maalaea, and Puna Generating Stations with 2016 actuals and 2028 projections after controls
- **IMPROVE historical extinction component data** — AmmSO4, AmmNO3, OMC, EC, Sea Salt, Fine Soil, Rayleigh by Class I area and 5-year period
- **EPA TSD reference tables** — baseline and projected deciview values by Class I area and IMPROVE site
- **WRAP TSS glidepath data** — URP glidepath with visibility projections

### Why PDF conversion fails

A straight PDF export flattens the multi-column scenario structure, loses cell-to-annotation relationships, strips formula context, and destroys the spatial layout that makes column semantics legible. The analyst notes — which are the most legally valuable content — become divorced from the values they explain.

### Why plain text-chunking fails

The value of this spreadsheet is in **cell relationships**: which number belongs to which scenario (control-scaled vs unscaled), which Class I area, which pollutant, which year. Row-by-row text without column headers repeating is ambiguous. "6.5103" alone is meaningless; "Haleakala NP RPG 2028, MID days, control-scaled: 6.5103 dv" is citable.

---

## Sheet Inventory

| Sheet | Rows × Cols | Content Type | Chunk Strategy |
|-------|------------|-------------|----------------|
| `index` | 25 × 3 | TOC + descriptions | Single metadata chunk |
| `HI_AppV_2024` | 159 × 24 | Multi-table analytical model | One chunk per logical table section |
| `TSS_2028` | 35 × 11 | WRAP TSS projections + PNG refs | One chunk per data section |
| `TSS_URP` | 55 × 19 | URP glidepath CSV data | One chunk per data series |
| `TSS_IMPROVE` | 87 × 12 | IMPROVE extinction components | One chunk per monitoring site |
| `WhitePaper` | 12 × 11 | White paper reference table | Single chunk |
| `EPA_TSD_vis` | 25 × 10 | EPA TSD visibility tables | One chunk per table |

### HI_AppV_2024 logical sections (sub-chunked)

| Rows | Content |
|------|---------|
| 1–44 | Table V-1 — Haleakala NP RPG calculation (6-step chain, 4 scenario columns) |
| 45–82 | Table V-2 — Hawaii Volcanoes NP RPG calculation |
| 83–115 | Table V-3 — Relative Effect of Controls on Total Projected Emissions (by source category: NOx/SO2/PM10) |
| 116–159 | Table V-4 — Per-facility emission reductions (30+ emission units, with control measure descriptions) |

---

## Parsing Architecture: Two-Tier Approach

Excel spreadsheets encountered in SIP dockets vary widely in structure — a flat emissions inventory looks nothing like a multi-scenario RPG calculation workbook, which looks nothing like a four-factor cost analysis. A single set of hardcoded heuristics cannot handle all of these reliably.

The parser uses a **two-tier strategy** that escalates to AI-assisted structure detection for complex sheets:

### Tier 1 — Generic heuristic parsing (always runs first)

Applies to any sheet and produces usable chunks without Claude:

- Scan for **header rows**: rows where most non-empty cells are strings and the following row contains mostly numbers
- Treat each header row as the start of a new table section
- Format each data row as `ColumnHeader: value` pairs, one row per line
- Group consecutive data rows belonging to the same table into one chunk (~40–50 rows max before splitting)
- Append any adjacent string-heavy columns (to the right of the data) as `[Note: ...]` inline

This works well for:
- Simple flat tables (one header row, data below) — emissions inventories, monitoring data tables, reference value tables
- Small reference sheets (WhitePaper, EPA_TSD_vis in the reference workbook)
- Any sheet under ~50 rows with a clear header structure

### Tier 2 — AI-assisted structure detection (escalates for complex sheets)

Triggered when a sheet exceeds complexity thresholds:
- More than **80 rows**, OR
- More than **3 distinct header-like row patterns** detected by Tier 1, OR
- Column count exceeds **15** (suggests multi-scenario or multi-group layout)

When triggered, a compact representation of the sheet (cell values only, whitespace-collapsed, truncated to fit context) is sent to Claude (Haiku — lightweight task) with a prompt asking it to return a JSON layout map:

```json
{
  "sheet_description": "Multi-table RPG calculation workbook...",
  "tables": [
    {
      "title": "Table V-1: Projected 2028 RPG For Haleakala NP",
      "start_row": 7,
      "end_row": 44,
      "header_rows": [10, 11, 12],
      "column_groups": [
        {"label": "MID, no controls", "cols": [4]},
        {"label": "MID, control-scaled", "cols": [5]},
        {"label": "Clearest Days, no controls", "cols": [6]},
        {"label": "Clearest Days, control-scaled", "cols": [7]}
      ],
      "note_cols": [8, 10]
    },
    ...
  ]
}
```

The parser then uses this layout map to produce properly bounded, richly labelled chunks — the same formatting as Tier 1 but with accurate section boundaries and correct column semantics.

This is the same pattern as `ingestion/figure_extractor.py` — use Claude for hard structural understanding, do the text formatting mechanically.

**Cost:** One Haiku call per complex sheet, similar cost to entity extraction. Result is cached in the same 5-minute TTL window as other extraction steps.

### Fallback

If the Tier 2 Claude call fails (API error, timeout, malformed JSON), the parser falls back to Tier 1 output for that sheet and logs a warning. The document still ingests successfully — Tier 1 chunks are usable, just with less precise section boundaries.

---

## Approach: Structured Text Extraction

At ingestion time, `ExcelParser` converts each logical table section into a **context-rich text block** that:

1. **Repeats column headers with every data row** — so "6.5103" becomes "RPG Projection 2028 (MID, control-scaled): 6.5103 dv"
2. **Attaches adjacent analyst notes to the values they annotate** — notes columns are appended inline as `[Note: ...]`
3. **Includes table title, source reference, and sheet description** as preamble to each chunk
4. **Preserves scenario context** — multi-column tables include column group headers (e.g., "Control-Scaled MID / Unscaled MID / Control-Scaled CDD / Unscaled CDD")
5. **Formats multi-row grouped data** (e.g., all extinction components for one IMPROVE site in one block)

### Example output chunk — Table V-1 (Haleakala NP RPG)

```
Sheet: HI_AppV_2024 — Hawaii Submitted RH Plan RPG Adjustment (EPA-added formulas)
Source: Hawaii Regional Haze SIP, August 2024, Appendix V (dated November 2023)

Table V-1: Projected 2028 Reasonable Progress Goals (RPG) For Haleakala NP

RPG Projection 2028 (MID, no controls): 7.1 dv
RPG Projection 2028 (MID, control-scaled): 6.5103 dv [Note: Plan table shows 6.5099; formula result differs. Step #6: RPG = Normalization Factor × control-scaled DOH dv]
RPG Projection 2028 (Clearest Days, no controls): 0.5 dv
RPG Projection 2028 (Clearest Days, control-scaled): 0.3962 dv

Normalization Factor (MID): 0.9600 — ratio of EPA MID deciview to DOH unscaled deciview. Step #5.
Normalization Factor (Clearest Days): 1.0248

WRAP TSS 2028 Projection (MID): 7.1 dv — EPA modeling, visibility-processed for WRAP TSS by Ramboll
WRAP TSS 2028 Projection (Clearest Days): 0.5 dv

DOH-CAB 2028 Projection (MID, no controls): 7.3955 dv
DOH-CAB 2028 Projection (MID, control-scaled): 6.7813 dv [Note: Plan table shows 6.7812]
DOH-CAB 2028 Projection (Clearest Days, no controls): 0.4879 dv
DOH-CAB 2028 Projection (Clearest Days, control-scaled): 0.3866 dv

Scenario comparison:
  Volcano SO₂ = 2,089,368 TPY throughout: RPG = 7.0684 dv (MID), 0.4889 dv (Clearest)
  Volcano SO₂ = 1,812,639 TPY throughout: RPG = 7.0671 dv (MID), 0.4886 dv (Clearest)
```

### Example output chunk — Table V-4 (per-facility, Maalaea Generating Station)

```
Sheet: HI_AppV_2024 — Table V-4: Apply Relative Control Effect to 2016 Actuals
Point Sources — Maalaea Generating Station

DEG M7: 2016 actual NOx: 99 tpy, SO2: 3 tpy, PM10: 1 tpy
  2028 after controls NOx: 9.9 tpy, SO2: 3 tpy, PM10: 1 tpy
  2016–2028 NOx reduction: 89.1 tpy
  Control measure: Install SCR by end of 2027 or shut down by 2037

DEG M10: 2016 actual NOx: 418 tpy, SO2: 29 tpy, PM10: 8 tpy
  2028 after controls NOx: 41.8 tpy
  2016–2028 NOx reduction: 376.2 tpy
  Control measure: Install SCR by end of 2027 or shut down by 2030
...
[Note: Total reductions sum to 2,927 tpy NOx; plan shows 2,916 tpy. Discrepancy does not
account for the difference between RPG 6.5099 and 6.5103. Changing to 2,927 gives RPG 6.5102.]
```

---

## Implementation

### New files

**`ingestion/excel_parser.py`**

```python
class ExcelParser:
    def parse(self, file_path: Path, document_id: str, document_name: str) -> ParsedDocument
```

Returns a `ParsedDocument` with `list[ParsedBlock]` — the same output schema as `PDFParser`, so the existing `Chunker → Embedder → PGVectorStore` pipeline requires no changes.

Key responsibilities:
- Load workbook with `openpyxl` (`data_only=True` to get computed cell values, not formulas)
- Parse the `index` sheet (if present) to build sheet descriptions used as chunk preamble
- For each sheet: run Tier 1 heuristic parsing; escalate to Tier 2 (Claude layout detection) if complexity thresholds are exceeded
- Apply the layout map (from Tier 1 heuristics or Tier 2 Claude output) to produce formatted text chunks
- Use **sheet index as `page_number`** (sheet 0, 1, 2…) since Excel has no page concept

**`tests/test_excel_parser.py`**

Unit tests against the reference workbook.

### Modified files

**`ingestion/ingestion_service.py`**
- Detect file extension: `.pdf` → `PDFParser`, `.xlsx` → `ExcelParser`
- Add `document_type: str` field to document registry (`"pdf"` or `"excel"`)

**`ingestion/api/documents_api.py`**
- Accept `.xlsx` in file type validation (currently only `.pdf`)
- Pass `content_type` / file extension through to ingestion service

**`shared/models/schemas.py`**
- Add `document_type: str = "pdf"` to `DocumentRecord` (or equivalent schema)

**`ingestion/frontend/src/` (ingestion UI)**
- Update file input `accept` attribute to include `.xlsx`
- Show file type badge (PDF / Excel) on document cards

**`query/frontend/src/components/sources/SourceCard.tsx`**

See the [Source Card Design](#source-card-design) section below for full visual spec.

---

## Page Numbers for Excel

Excel has no pages. The existing system requires `page_numbers: list[int]` for every chunk.

**Convention:** Use the **0-indexed sheet position** as the page number.

| Sheet | page_number |
|-------|-------------|
| index | 0 |
| HI_AppV_2024 | 1 |
| TSS_2028 | 2 |
| TSS_URP | 3 |
| TSS_IMPROVE | 4 |
| WhitePaper | 5 |
| EPA_TSD_vis | 6 |

The `doc_page_numbers` field stores the sheet name (e.g., `["HI_AppV_2024"]`), which is what the lawyer would reference when citing a specific table.

The source card "page" display for Excel chunks shows the sheet name rather than a page number (e.g., `Sheet: HI_AppV_2024` instead of `p. 1`).

---

## Source Card Design

Excel source cards differ from PDF source cards in three ways: no PDF viewer, page label replaced by sheet name, and no text truncation. Everything else (header layout, index badge, section title, left border accent) stays the same.

### Visual comparison

**Current PDF card:**
```
#1  Hawaii SIP    p. 22–23    § 2. The EPA incorrectly...     [TABLE] [View]
┃ "Accordingly, Alaska did not use WEP in determining the dominant..."
                                                           [Show more]
```

**Excel card:**
```
#1  EPA-R09-..._attachment_5.xlsx    HI_AppV_2024    § Table V-1    [EXCEL]
┃ Sheet: HI_AppV_2024 — Hawaii Submitted RH Plan RPG Adjustment
┃ Source: Hawaii Regional Haze SIP, Appendix V (November 2023)
┃
┃ Table V-1: Projected 2028 Reasonable Progress Goals For Haleakala NP
┃
┃ RPG Projection 2028 (MID, no controls): 7.1 dv
┃ RPG Projection 2028 (MID, control-scaled): 6.5103 dv
┃   [Note: Plan table shows 6.5099 — formula result differs]
┃ Normalization Factor (MID): 0.9600
┃ WRAP TSS 2028 Projection: 7.1 dv
┃ ...
```

### Header row changes

| Element | PDF | Excel |
|---------|-----|-------|
| Page label | `p. 22–23` (from `page_numbers`) | Sheet name (from `doc_page_numbers[0]`) |
| Section title | `§ 2. The EPA incorrectly…` | `§ Table V-1` (table name from `section_title`) |
| Type badge | `[TABLE]` amber / `[FIGURE]` purple / none | `[EXCEL]` green — always shown |
| Action button | `[View]` — opens PDF viewer | Hidden — no PDF to navigate to |
| Left border | Amber (table) / Purple (figure) / Olive (text) | **Green** (`border-l-emerald-500`) |

### Body text changes

| Aspect | PDF | Excel |
|--------|-----|-------|
| Truncation | 280 chars, "Show more" toggle | **No truncation** — full text always shown |
| Rendering | Blockquote italic (prose) or HTML table (markdown pipe syntax) | `whitespace-pre-wrap` monospace-ish block — preserves the key: value line structure |
| Caveat note | "AI-generated — verify against PDF" for figures/table descriptions | None |

### Detection

The card checks `source.document_type === 'excel'` (added to `SourceChunk` schema) to switch rendering modes. This is cleaner than sniffing the filename extension.

### Schema change

`SourceChunk` in `shared/models/schemas.py` gets one new optional field:

```python
document_type: str = "pdf"  # "pdf" | "excel"
```

The same field is added to `DocumentRecord` at ingestion time and propagated through the vector store into every retrieved chunk.

The frontend `SourceChunk` type in `query/frontend/src/types/api.ts` gets the matching addition:

```typescript
document_type?: 'pdf' | 'excel'
```

---

## Out of Scope (this iteration)

- **Chart/image extraction**: The TSS_2028 and TSS_URP sheets contain PNG filenames (e.g., `HALE_MID_2028-visibility-projecti.png`) but the images themselves are embedded in the workbook as binary objects. Extracting and describing them via the vision pipeline is deferred.
- **Formula tracing**: `openpyxl` with `data_only=True` gives computed values but not formula strings. Showing formulas alongside values would require a second pass with `data_only=False`. Deferred — the analyst notes already explain the formula logic in plain English.
- **Live recalculation / what-if queries**: Not in scope. The spreadsheet is ingested as a static snapshot of its computed values.
- **Generalisation beyond SIP workbooks**: The two-tier approach handles a wide range of spreadsheet structures, but workbooks with unusual layouts (e.g., interleaved narrative and data, pivot tables, or heavily merged cells) may still produce imperfect chunks. These can be improved iteratively as new file types are encountered.

---

## Test Cases

The following queries against the reference workbook should return correct, citable answers:

| Query | Expected answer |
|-------|----------------|
| What is Hawaii's RPG for Haleakala NP for the most impaired days? | 6.51 dv (control-scaled), 7.1 dv (unscaled) |
| What is the normalization factor used in Hawaii's RPG calculation? | 0.9600 (MID), 1.0248 (Clearest Days) |
| What discrepancies did the reviewer find between the plan's published values and the formula results? | SO₂ reduction total: plan shows 2,916 tpy but sum is 2,927 tpy; RPG 6.5099 vs formula 6.5103; DOH value 6.7812 vs formula 6.7813 |
| What control measure is required for DEG M10 at Maalaea Generating Station? | Install SCR by end of 2027 or shut down by 2030; NOx reduction 376.2 tpy |
| What were the 2028 projected SO₂ emissions from point sources before controls? | 19,248 tpy |
| What volcano SO₂ assumption was used in the official Hawaii RPG submission? | 2,089,368 TPY (baseline); alternative scenario uses 1,812,639 TPY |
| What is the most recent IMPROVE deciview for Haleakala NP on the 20% most impaired days? | 7.27 dv (2014–2018 period) |

---

## Files to Change Summary

| File | Change |
|------|--------|
| `ingestion/excel_parser.py` | **New** — Tier 1 heuristic parser + Tier 2 Claude layout detection |
| `ingestion/ingestion_service.py` | Route `.xlsx` to ExcelParser; store `document_type` |
| `ingestion/api/documents_api.py` | Accept `.xlsx` uploads |
| `shared/models/schemas.py` | Add `document_type` to document schema |
| `ingestion/frontend/src/` | Accept `.xlsx` in file input; show file type badge |
| `query/frontend/src/components/sources/SourceCard.tsx` | Green border + EXCEL badge; sheet name as page label; no truncation; pre-wrap text block; hide View button |
| `query/frontend/src/types/api.ts` | Add `document_type` field to `SourceChunk` |
| `tests/test_excel_parser.py` | **New** — unit tests against reference workbook |
| `pyproject.toml` | `openpyxl` already added as dependency |
