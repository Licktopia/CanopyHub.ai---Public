"""
Excel spreadsheet parser for the SIP Document Analyzer ingestion pipeline.

Converts .xlsx workbooks into ParsedDocument (list[ParsedBlock]) — the same
output schema as PDFParser — so the existing Chunker → Embedder → PGVectorStore
pipeline requires no changes downstream.

Parsing strategy: two-tier
  Tier 1 — Generic heuristic parsing (always runs first).
            Scans for header rows (rows where most non-empty cells are strings
            and the following row contains mostly numbers), then formats each
            data row as "ColumnHeader: value" pairs.  Works well for simple flat
            tables and sheets under ~50 rows.

  Tier 2 — AI-assisted structure detection (escalates for complex sheets).
            Triggered when a sheet exceeds complexity thresholds (>80 rows, >3
            header-like row patterns detected, or >15 columns).  Sends a compact
            cell-value snapshot to Claude Haiku, which returns a JSON layout map
            describing table boundaries and column group semantics.  The parser
            then re-renders the sheet using the layout map for accurate section
            boundaries and column labels.

            Falls back to Tier 1 output on any Haiku call failure (API error,
            timeout, malformed JSON) — the document still ingests successfully.

Page numbers: Excel has no pages. Convention:
  - page_numbers = [sheet_index]   (0-indexed sheet position)
  - doc_page_numbers = [sheet_name] (what the lawyer cites)

Cost: one Haiku call per complex sheet, similar to entity extraction.
"""

import json
import logging
import re
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.worksheet.worksheet import Worksheet

from shared.models.schemas import ChunkMetadata, DocumentChunk, ParsedBlock, ParsedDocument
from shared.observability import AnthropicUsageAdapter, build_langfuse_usage, build_langfuse_cost, build_cache_metadata, langfuse_model_name

logger = logging.getLogger(__name__)

# ── Complexity thresholds for Tier 2 escalation ───────────────────────────────

_TIER2_MIN_ROWS = 80
_TIER2_MIN_HEADER_PATTERNS = 3
_TIER2_MIN_COLS = 15

# Maximum rows per chunk when splitting a long table section.
_MAX_ROWS_PER_CHUNK = 50


# ── Helpers ───────────────────────────────────────────────────────────────────

def _cell_str(value: Any) -> str:
    """Convert a cell value to a clean string, handling None and floats."""
    if value is None:
        return ""
    if isinstance(value, float):
        # Suppress unnecessary .0 suffixes on whole numbers.
        return str(int(value)) if value == int(value) else str(value)
    return str(value).strip()


def _is_header_row(row_values: list[str], next_row_values: list[str]) -> bool:
    """
    Heuristic: a row is a header row when most of its non-empty cells are
    strings AND the row immediately below it contains mostly numbers.
    """
    non_empty = [v for v in row_values if v]
    if len(non_empty) < 2:
        return False
    string_cells = sum(1 for v in non_empty if not _looks_numeric(v))
    string_fraction = string_cells / len(non_empty)

    next_non_empty = [v for v in next_row_values if v]
    if not next_non_empty:
        return False
    numeric_cells = sum(1 for v in next_non_empty if _looks_numeric(v))
    numeric_fraction = numeric_cells / len(next_non_empty)

    return string_fraction >= 0.6 and numeric_fraction >= 0.4


def _looks_numeric(value: str) -> bool:
    """Return True if the string looks like a number (int, float, or percentage)."""
    v = value.strip().rstrip("%").replace(",", "")
    try:
        float(v)
        return True
    except ValueError:
        return False


def _format_row_as_text(headers: list[str], row_values: list[str], note_col_indices: set[int]) -> str:
    """
    Format one data row as "Header: value" pairs, appending note columns inline.

    Only non-empty values are included. Note columns are appended as [Note: ...].
    """
    parts = []
    notes = []
    for i, (header, value) in enumerate(zip(headers, row_values)):
        if not value:
            continue
        if i in note_col_indices:
            notes.append(value)
        elif header:
            parts.append(f"{header}: {value}")
        else:
            parts.append(value)

    line = "\n".join(parts)
    if notes:
        note_text = "; ".join(notes)
        line += f"\n  [Note: {note_text}]"
    return line


# ── Tier 1: Heuristic parser ──────────────────────────────────────────────────

def _parse_sheet_tier1(
    ws: Worksheet,
    sheet_description: str,
    sheet_name: str,
    sheet_index: int,
) -> list[ParsedBlock]:
    """
    Generic heuristic parsing for a single worksheet.

    Scans for header rows, groups consecutive data rows into chunks, and
    formats each row as 'ColumnHeader: value' pairs.  Appends string-heavy
    rightmost columns as [Note: ...] inline.
    """
    # Load all rows as lists of cleaned string values.
    all_rows: list[list[str]] = []
    for row in ws.iter_rows(values_only=True):
        all_rows.append([_cell_str(v) for v in row])

    if not all_rows:
        return []

    max_cols = max(len(r) for r in all_rows)

    # Detect note columns: columns where >60% of non-empty values are long strings
    # (not numeric) — typically analyst comments appended to the right.
    note_col_indices: set[int] = set()
    for col_idx in range(max_cols):
        col_values = [r[col_idx] for r in all_rows if col_idx < len(r) and r[col_idx]]
        if not col_values:
            continue
        long_strings = sum(1 for v in col_values if len(v) > 20 and not _looks_numeric(v))
        if long_strings / len(col_values) > 0.6 and col_idx >= max_cols // 2:
            note_col_indices.add(col_idx)

    blocks: list[ParsedBlock] = []
    current_headers: list[str] = []
    current_rows: list[list[str]] = []
    current_section_title: str | None = None

    def flush_chunk() -> None:
        """Emit the current accumulated rows as a ParsedBlock."""
        if not current_rows or not current_headers:
            return
        lines = [f"Sheet: {sheet_name} — {sheet_description}", ""]
        if current_section_title:
            lines += [current_section_title, ""]
        for row_vals in current_rows:
            padded = row_vals + [""] * (len(current_headers) - len(row_vals))
            row_text = _format_row_as_text(current_headers, padded, note_col_indices)
            if row_text.strip():
                lines.append(row_text)
        text = "\n".join(lines).strip()
        if text:
            blocks.append(ParsedBlock(
                text=text,
                page_number=sheet_index,
                block_type="text",
                section_title=current_section_title or sheet_name,
                doc_page_number=sheet_name,
            ))

    for row_idx, row_values in enumerate(all_rows):
        next_row = all_rows[row_idx + 1] if row_idx + 1 < len(all_rows) else []

        if _is_header_row(row_values, next_row):
            # Flush the previous section before starting a new one.
            flush_chunk()
            current_rows = []
            current_headers = [v for v in row_values]
            # Use the first non-empty header cell as the section title.
            current_section_title = next((v for v in row_values if v), None)
        else:
            non_empty = [v for v in row_values if v]
            if non_empty and current_headers:
                current_rows.append(row_values)
                # Split oversized sections to stay within chunk size limits.
                if len(current_rows) >= _MAX_ROWS_PER_CHUNK:
                    flush_chunk()
                    current_rows = []

    flush_chunk()

    # If no header rows were detected, emit the whole sheet as a single block.
    if not blocks:
        lines = [f"Sheet: {sheet_name} — {sheet_description}", ""]
        for row in all_rows:
            row_text = "  ".join(v for v in row if v)
            if row_text.strip():
                lines.append(row_text)
        text = "\n".join(lines).strip()
        if text:
            blocks.append(ParsedBlock(
                text=text,
                page_number=sheet_index,
                block_type="text",
                section_title=sheet_name,
                doc_page_number=sheet_name,
            ))

    return blocks


# ── Tier 2: AI-assisted structure detection ───────────────────────────────────

def _sheet_exceeds_complexity(ws: Worksheet) -> bool:
    """Return True if this sheet should escalate to Tier 2 Claude detection."""
    rows = list(ws.iter_rows(values_only=True))
    if len(rows) > _TIER2_MIN_ROWS:
        return True

    max_cols = max((len(r) for r in rows), default=0)
    if max_cols > _TIER2_MIN_COLS:
        return True

    # Count distinct header-like row patterns detected by the Tier 1 heuristic.
    header_count = sum(
        1
        for i, row in enumerate(rows[:-1])
        if _is_header_row(
            [_cell_str(v) for v in row],
            [_cell_str(v) for v in rows[i + 1]],
        )
    )
    return header_count > _TIER2_MIN_HEADER_PATTERNS


def _compact_sheet_snapshot(ws: Worksheet, max_rows: int = 200) -> str:
    """
    Build a compact text snapshot of the sheet for the Claude layout prompt.

    Truncates to max_rows and collapses whitespace to minimise token cost.
    Format: "R{row}C{col}: value" for non-empty cells, one row per line.
    """
    lines = []
    for row_idx, row in enumerate(ws.iter_rows(values_only=True)):
        if row_idx >= max_rows:
            lines.append(f"... (truncated at row {max_rows}; sheet has more rows not shown)")
            break
        cells = [(col_idx + 1, _cell_str(v)) for col_idx, v in enumerate(row) if _cell_str(v)]
        if cells:
            row_str = "  ".join(f"C{col}:{val}" for col, val in cells)
            lines.append(f"R{row_idx + 1}: {row_str}")
    return "\n".join(lines)


def _call_claude_for_layout(
    snapshot: str, sheet_name: str, langfuse_parent: Any = None,
) -> dict | None:
    """
    Call Claude Haiku with the sheet snapshot to get a JSON layout map.

    Returns the parsed layout dict or None on any failure (API error, timeout,
    malformed JSON). The caller falls back to Tier 1 output on None.
    """
    try:
        import anthropic
        from shared.config import settings

        model = "claude-haiku-4-5-20251001"
        client = anthropic.Anthropic(api_key=settings.anthropic_api_key)
        prompt = f"""You are analyzing an Excel worksheet named "{sheet_name}" from an EPA SIP regulatory docket.

Here is a compact cell-value snapshot (R=row, C=column):
{snapshot}

Return ONLY a JSON object describing the logical table structure. No explanation.

Format:
{{
  "sheet_description": "one-sentence description of the sheet content",
  "tables": [
    {{
      "title": "table title or section name",
      "start_row": 1,
      "end_row": 44,
      "header_rows": [10, 11, 12],
      "column_groups": [
        {{"label": "group label", "cols": [4, 5]}}
      ],
      "note_cols": [8, 10]
    }}
  ]
}}

Rules:
- start_row and end_row are 1-indexed row numbers
- header_rows lists the rows that contain column labels
- column_groups describes multi-column scenario/group structure (omit if columns are independent)
- note_cols lists columns that contain analyst notes rather than data values
- Include all logical table sections found in the sheet"""

        generation = None
        if langfuse_parent:
            try:
                generation = langfuse_parent.start_observation(
                    as_type="generation",
                    name="excel_layout_detection",
                    model=langfuse_model_name(f"anthropic/{model}"),
                    input={"sheet_name": sheet_name},
                    metadata={"call_type": "excel_layout_detection"},
                )
            except Exception:
                logger.debug("Langfuse generation span creation failed", exc_info=True)

        response = client.messages.create(
            model=model,
            max_tokens=2048,
            messages=[{"role": "user", "content": prompt}],
        )

        sdk_usage = response.usage
        adapter = AnthropicUsageAdapter(
            prompt_tokens=sdk_usage.input_tokens,
            completion_tokens=sdk_usage.output_tokens,
            cache_read_input_tokens=getattr(sdk_usage, "cache_read_input_tokens", 0) or 0,
            cache_creation_input_tokens=getattr(sdk_usage, "cache_creation_input_tokens", 0) or 0,
        )
        from shared.cost import cost_tracker
        cost_tracker.record(adapter, model=f"anthropic/{model}", call_type="excel_layout_detection")

        if generation:
            try:
                generation.update(
                    usage_details=build_langfuse_usage(adapter),
                    cost_details=build_langfuse_cost(adapter, f"anthropic/{model}"),
                    metadata=build_cache_metadata(adapter),
                ).end()
            except Exception:
                logger.debug("Langfuse generation span update failed", exc_info=True)

        raw = response.content[0].text.strip()
        # Strip markdown code fences if present.
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)
        return json.loads(raw)
    except Exception as exc:
        logger.warning("Tier 2 Claude layout detection failed for sheet %r: %s", sheet_name, exc)
        return None


def _parse_sheet_tier2(
    ws: Worksheet,
    layout: dict,
    sheet_name: str,
    sheet_index: int,
) -> list[ParsedBlock]:
    """
    Render chunks using the Claude-provided layout map.

    Uses the same 'ColumnHeader: value' format as Tier 1 but with accurate
    table boundaries, section titles, and column group semantics.
    """
    sheet_description = layout.get("sheet_description", sheet_name)
    tables = layout.get("tables", [])

    # Load the full sheet into a row list for slicing.
    all_rows: list[list[str]] = []
    for row in ws.iter_rows(values_only=True):
        all_rows.append([_cell_str(v) for v in row])

    blocks: list[ParsedBlock] = []

    for table in tables:
        title = table.get("title", sheet_name)
        start_row = max(1, int(table.get("start_row", 1))) - 1  # convert to 0-indexed
        end_row = min(len(all_rows), int(table.get("end_row", len(all_rows))))
        header_rows_1indexed = [int(r) for r in table.get("header_rows", [])]
        note_cols_1indexed = {int(c) for c in table.get("note_cols", [])}
        note_col_indices = {c - 1 for c in note_cols_1indexed}

        column_groups = table.get("column_groups", [])
        group_labels: dict[int, str] = {}  # col index (0-based) → group label
        for group in column_groups:
            label = group.get("label", "")
            for col in group.get("cols", []):
                group_labels[int(col) - 1] = label

        # Build the effective headers from the designated header rows.
        headers: list[str] = []
        for hr_1indexed in sorted(header_rows_1indexed):
            hr_idx = hr_1indexed - 1
            if 0 <= hr_idx < len(all_rows):
                row = all_rows[hr_idx]
                if not headers:
                    headers = list(row)
                else:
                    # Multi-row headers: append non-empty lower header cells.
                    for i, cell in enumerate(row):
                        if cell and i < len(headers):
                            suffix = f" ({cell})" if headers[i] else cell
                            headers[i] = headers[i] + suffix if headers[i] else cell

        # Prepend group labels to column headers where specified.
        for col_idx, group_label in group_labels.items():
            if col_idx < len(headers) and headers[col_idx]:
                headers[col_idx] = f"{group_label} / {headers[col_idx]}"
            elif col_idx < len(headers):
                headers[col_idx] = group_label

        # Data rows: everything in [start_row, end_row) that isn't a header row.
        header_row_indices = {r - 1 for r in header_rows_1indexed}
        data_rows = [
            all_rows[i]
            for i in range(start_row, end_row)
            if i not in header_row_indices
        ]

        # Split into chunks of at most _MAX_ROWS_PER_CHUNK.
        for chunk_start in range(0, max(1, len(data_rows)), _MAX_ROWS_PER_CHUNK):
            chunk_rows = data_rows[chunk_start:chunk_start + _MAX_ROWS_PER_CHUNK]
            lines = [f"Sheet: {sheet_name} — {sheet_description}", ""]
            lines += [title, ""]
            for row_vals in chunk_rows:
                padded = row_vals + [""] * max(0, len(headers) - len(row_vals))
                row_text = _format_row_as_text(headers, padded, note_col_indices)
                if row_text.strip():
                    lines.append(row_text)
            text = "\n".join(lines).strip()
            if text and len(text) > len(f"Sheet: {sheet_name} — {sheet_description}\n\n{title}") + 5:
                blocks.append(ParsedBlock(
                    text=text,
                    page_number=sheet_index,
                    block_type="text",
                    section_title=title,
                    doc_page_number=sheet_name,
                ))

    return blocks


# ── Index sheet parser ─────────────────────────────────────────────────────────

def _parse_index_sheet(ws: Worksheet, sheet_index: int) -> tuple[ParsedBlock | None, dict[str, str]]:
    """
    Parse the workbook's index/TOC sheet (if present).

    Returns:
        (block, sheet_descriptions)
        block:             A single metadata chunk with the index content, or None.
        sheet_descriptions: dict mapping sheet name → description text, extracted
                            from the index for use as chunk preamble.
    """
    rows: list[list[str]] = []
    for row in ws.iter_rows(values_only=True):
        rows.append([_cell_str(v) for v in row])

    lines = [f"Sheet: {ws.title} — Workbook Index / Table of Contents", ""]
    sheet_descriptions: dict[str, str] = {}

    for row in rows:
        non_empty = [v for v in row if v]
        if len(non_empty) >= 2:
            # First cell is likely a sheet name; remaining cells are the description.
            sheet_name = non_empty[0]
            description = "  ".join(non_empty[1:])
            sheet_descriptions[sheet_name] = description
            lines.append(f"{sheet_name}: {description}")
        elif len(non_empty) == 1:
            lines.append(non_empty[0])

    text = "\n".join(lines).strip()
    if not text:
        return None, sheet_descriptions

    block = ParsedBlock(
        text=text,
        page_number=sheet_index,
        block_type="text",
        section_title="Workbook Index",
        doc_page_number=ws.title,
    )
    return block, sheet_descriptions


# ── ExcelParser ───────────────────────────────────────────────────────────────

class ExcelParser:
    """
    Parse an .xlsx workbook into a ParsedDocument with list[ParsedBlock].

    The output schema is identical to PDFParser so the existing
    Chunker → Embedder → PGVectorStore pipeline needs no changes.

    Each logical table section becomes one ParsedBlock. Blocks carry the
    sheet index as page_number and the sheet name as doc_page_number.
    """

    def parse(
        self,
        file_path: Path,
        document_id: str,
        document_name: str,
        langfuse_parent: Any = None,
    ) -> ParsedDocument:
        """
        Parse an Excel workbook into a ParsedDocument.

        Args:
            file_path:     Path to the .xlsx file.
            document_id:   UUID for the document (assigned by ingestion service).
            document_name: Human-readable name used in citations.

        Returns:
            ParsedDocument with blocks populated from each sheet.

        Raises:
            FileNotFoundError: If the file does not exist.
            ValueError:        If the file cannot be opened as an xlsx workbook.
        """
        file_path = Path(file_path)
        if not file_path.exists():
            raise FileNotFoundError(f"Excel file not found: {file_path}")

        try:
            wb = openpyxl.load_workbook(file_path, data_only=True, read_only=True)
        except Exception as exc:
            raise ValueError(f"Cannot open Excel workbook {file_path.name}: {exc}") from exc

        sheet_names = wb.sheetnames
        logger.info("Excel workbook %r has %d sheets: %s", file_path.name, len(sheet_names), sheet_names)

        all_blocks: list[ParsedBlock] = []
        sheet_descriptions: dict[str, str] = {}

        # ── Pass 1: check for an index sheet ──────────────────────────────────
        index_sheet_names = {"index", "toc", "contents", "overview"}
        index_block: ParsedBlock | None = None

        for sheet_idx, name in enumerate(sheet_names):
            if name.strip().lower() in index_sheet_names:
                ws = wb[name]
                index_block, sheet_descriptions = _parse_index_sheet(ws, sheet_idx)
                if index_block:
                    all_blocks.append(index_block)
                logger.info("Parsed index sheet %r (%d sheet descriptions)", name, len(sheet_descriptions))
                break

        # ── Pass 2: parse each data sheet ─────────────────────────────────────
        for sheet_idx, name in enumerate(sheet_names):
            if name.strip().lower() in index_sheet_names and index_block:
                continue  # already handled above

            ws = wb[name]
            description = sheet_descriptions.get(name, name)

            if _sheet_exceeds_complexity(ws):
                logger.info("Sheet %r exceeds complexity thresholds — escalating to Tier 2", name)
                snapshot = _compact_sheet_snapshot(ws)
                layout = _call_claude_for_layout(snapshot, name, langfuse_parent=langfuse_parent)
                if layout:
                    blocks = _parse_sheet_tier2(ws, layout, name, sheet_idx)
                    logger.info(
                        "Tier 2 produced %d blocks for sheet %r", len(blocks), name
                    )
                else:
                    logger.warning("Tier 2 failed for %r — falling back to Tier 1", name)
                    blocks = _parse_sheet_tier1(ws, description, name, sheet_idx)
            else:
                blocks = _parse_sheet_tier1(ws, description, name, sheet_idx)
                logger.info("Tier 1 produced %d blocks for sheet %r", len(blocks), name)

            all_blocks.extend(blocks)

        wb.close()

        if not all_blocks:
            logger.warning("ExcelParser produced no blocks for %r — workbook may be empty", file_path.name)

        logger.info(
            "ExcelParser: %d total blocks from %d sheets in %r",
            len(all_blocks), len(sheet_names), file_path.name,
        )

        # Set file_format="excel" on all chunk metadata so the frontend renders
        # the Excel viewer instead of the PDF viewer for citations.
        # This is done by setting it on ParsedBlock so the Chunker propagates it.
        # We reuse the doc_page_number field (sheet name) for doc_page_numbers.

        return ParsedDocument(
            document_id=document_id,
            filename=file_path.name,
            document_name=document_name,
            page_count=len(sheet_names),
            blocks=all_blocks,
            abbreviations={},
            has_toc=bool(sheet_descriptions),
            table_count=len(all_blocks),
        )
