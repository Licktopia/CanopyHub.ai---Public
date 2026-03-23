"""
Entity extraction module — Phase 4 Task 7.

For each chunk ingested, runs a single Light model call to extract all named
entities defined in data/domain/entity_taxonomy.yaml. Aggregates results into
a document-level EntityIndex stored in the document registry.

Why ingestion-time rather than query-time extraction?
  Standard RAG retrieval finds the most relevant chunks — it does not guarantee
  finding all chunks containing a given entity. Exhaustive enumeration queries
  ("list all facilities") require a pre-built index, not vector search.

Why one call per chunk extracting all entity types simultaneously?
  Eight separate calls per chunk × 800 chunks = 6400 API calls for one document.
  A single call per chunk reduces that to 800 calls with a modest prompt overhead.

Cost: ~$0.20 per 800-chunk document at Haiku pricing with prompt caching.
  The system prompt (taxonomy + rules) is prompt-cached for 1 hour — warm for
  the entire ingestion job and across multiple documents ingested in the same session.

Failure policy: per-chunk LLM failures are logged and skipped. Ingestion is never
  blocked by entity extraction. See INGESTION_MONITORING_AND_IMPROVEMENTS plan for
  the tracked improvement: retry logic + per-chunk error tracking.
"""

import json
import logging
import os
import random
import time
from collections import defaultdict
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

import litellm
import yaml


from typing import Any

from shared.config import settings
from shared.cost import cost_tracker
from shared.cost.tracker import CALL_TYPE_ENTITY_EXTRACTION
from shared.observability import build_langfuse_usage, build_langfuse_cost, build_cache_metadata, langfuse_model_name
from shared.models.schemas import (
    ChunkEntityMentions,
    DocumentChunk,
    DocumentEntityIndex,
    EntityIndexEntry,
    EntityMention,
)

logger = logging.getLogger(__name__)

# 5-minute ephemeral cache — same TTL as figure/table extraction.
#
# Why 5-minute (not 1-hour like the query flow)?
# All chunks of a single document are processed within one ingestion job,
# typically completing in under 10 minutes. The system prompt is identical
# across every chunk call, so the cache stays warm for the full job.
# The 5-minute write rate is ~37% cheaper than the 1-hour write rate:
#   5-min:  $1.25/MTok   vs   1-hour: $2.00/MTok
# The query flow uses 1-hour because questions are spaced minutes to hours
# apart — a different reuse pattern that justifies the higher write cost.
#
# NOTE: claude-haiku-4-5 requires a minimum of 4096 tokens to activate
# prompt caching. The entity extraction system prompt is ~1142 tokens
# (~5016 chars), well below this threshold. cache_control is included in
# the message so caching activates automatically if the prompt ever grows
# past 4096 tokens (e.g. after significant taxonomy expansion), but for
# now all entity extraction calls will be uncached.
_CACHE_CONTROL_5M: dict = {"type": "ephemeral"}

# Retry settings for rate limit errors — same values as figure_extractor.py.
# Exponential backoff with jitter: ~5s, ~10s, ~20s on attempts 1-3.
_MAX_RETRIES = 3
_RETRY_BASE_DELAY = 5.0  # seconds

# ── Taxonomy loading ───────────────────────────────────────────────────────────

# Base directory for program-specific taxonomy files.
_PROGRAMS_DIR = Path(__file__).parent / "domain" / "programs"

# Global fallback taxonomy used when no program-specific file exists.
_FALLBACK_TAXONOMY_PATH = _PROGRAMS_DIR / "global" / "entity_taxonomy.yaml"

# Per-program caches — keyed by program slug (or "" for the fallback).
# Avoids reloading the same taxonomy YAML on every EntityExtractor instantiation
# while supporting multiple programs in the same worker process.
_entity_types_cache: dict[str, list[dict]] = {}
_known_values_cache: dict[str, dict[str, dict[str, str]]] = {}
_system_prompt_cache: dict[str, str] = {}


def _load_taxonomy(program: str | None = None) -> None:
    """
    Load entity taxonomy for the given program and build normalization lookup + system prompt.

    Resolution order:
      1. ingestion/domain/programs/{program}/entity_taxonomy.yaml (program-specific)
      2. ingestion/domain/programs/global/entity_taxonomy.yaml (global fallback)

    Idempotent per program — safe to call multiple times; only executes once per
    program slug. Called in EntityExtractor.__init__() so the taxonomy is ready
    before any extraction calls are made.
    """
    cache_key = program or ""
    if cache_key in _entity_types_cache:
        return

    # Resolve taxonomy file path.
    path: Path | None = None
    if program:
        candidate = _PROGRAMS_DIR / program / "entity_taxonomy.yaml"
        if candidate.exists():
            path = candidate

    if path is None:
        if _FALLBACK_TAXONOMY_PATH.exists():
            path = _FALLBACK_TAXONOMY_PATH
        else:
            logger.warning(
                "No entity taxonomy found for program=%r and no fallback at %s — "
                "entity extraction will be disabled",
                program,
                _FALLBACK_TAXONOMY_PATH,
            )
            _entity_types_cache[cache_key] = []
            _known_values_cache[cache_key] = {}
            _system_prompt_cache[cache_key] = ""
            return

    with path.open(encoding="utf-8") as f:
        data = yaml.safe_load(f)

    entity_types: list[dict] = data.get("entity_types", [])
    known_values_lookup: dict[str, dict[str, str]] = {}

    for et in entity_types:
        eid = et["id"]
        known = et.get("known_values")
        if not known:
            continue  # open-ended type — no normalization

        lookup: dict[str, str] = {}
        for kv in known:
            if isinstance(kv, str):
                # Simple string entry (e.g. source_categories, regulatory_programs)
                lookup[kv.lower()] = kv
            elif isinstance(kv, dict):
                # Structured entry (class_i_areas, pollutants, agencies …)
                # Primary key is 'name' (for areas) or 'abbreviation' (for pollutants/agencies)
                canonical: str = kv.get("name") or kv.get("abbreviation") or ""
                if not canonical:
                    continue
                lookup[canonical.lower()] = canonical
                # Index explicit aliases
                for alias in kv.get("aliases", []):
                    if isinstance(alias, str):
                        lookup[alias.lower()] = canonical
                # For abbreviation entries, also index the full_name
                full_name: str = kv.get("full_name", "")
                if full_name:
                    lookup[full_name.lower()] = canonical

        known_values_lookup[eid] = lookup

    _entity_types_cache[cache_key] = entity_types
    _known_values_cache[cache_key] = known_values_lookup
    _system_prompt_cache[cache_key] = _build_system_prompt_text(entity_types)

    logger.info(
        "EntityExtractor: taxonomy loaded for program=%r (%s) — %d entity types, %d with known_values",
        program,
        path,
        len(entity_types),
        len(known_values_lookup),
    )


def _build_system_prompt_text(entity_types: list[dict]) -> str:
    """
    Build the extraction system prompt from a loaded taxonomy.

    Generating the prompt from the YAML keeps it automatically in sync when
    new entity types are added — no manual prompt updates needed.
    """
    entity_lines: list[str] = []
    for et in entity_types:
        # Use extraction_prompt if available, otherwise fall back to description.
        # Full guidance text is preserved — the previous 200-char truncation was
        # cutting off extraction instructions mid-sentence and degrading quality.
        guidance = (et.get("extraction_prompt") or et.get("description", "")).strip()
        guidance = guidance.replace("\n", " ")
        entity_lines.append(f"- {et['id']}: {guidance}")

    entity_block = "\n".join(entity_lines)
    empty_keys = ",\n".join(f'  "{et["id"]}": []' for et in entity_types)

    return f"""You are a named entity extractor for environmental regulatory documents.

Extract named entities of these types from the document text provided:

{entity_block}

Rules:
- Extract only proper names — never generic references ("the facility", "air pollutants", "the agency")
- For pollutants, use standard abbreviations (SO2, NOx, PM2.5, PM10, VOC, NH3, CO)
- Return ONLY valid JSON with exactly these {len(entity_types)} keys
- Use empty lists [] for entity types not present in the text

Return format:
{{
{empty_keys}
}}"""


# ── EntityExtractor ────────────────────────────────────────────────────────────

class EntityExtractor:
    """
    Extracts named entities from document chunks at ingestion time.

    One Light model call per chunk extracts all entity types simultaneously.
    The system prompt is prompt-cached for 5 minutes — warm for the entire
    ingestion job. Calls litellm directly (same pattern as FigureExtractor)
    to apply the 5-minute TTL; llm.query() hardcodes the 1-hour TTL used
    by the query flow and is not appropriate here.

    Construct once at application startup and inject into IngestionService.
    Do not create a new instance per document or per request.
    """

    def __init__(self, program: str | None = None) -> None:
        """
        Args:
            program: Regulatory program slug (e.g. "regional_haze", "naaqs").
                     Determines which entity_taxonomy.yaml is loaded. Pass None
                     to use the shared fallback taxonomy.
        """
        _load_taxonomy(program)  # Idempotent per program
        cache_key = program or ""
        self._entity_types = _entity_types_cache[cache_key]
        self._known_values_lookup = _known_values_cache[cache_key]
        self._system_prompt = _system_prompt_cache[cache_key]
        self._model = settings.model_light
        # LiteLLM reads ANTHROPIC_API_KEY from os.environ. pydantic-settings
        # loads .env into Python attributes but does NOT export to os.environ.
        if settings.anthropic_api_key:
            os.environ["ANTHROPIC_API_KEY"] = settings.anthropic_api_key

    def extract(
        self,
        chunks: list[DocumentChunk],
        on_progress: Callable[[int, int], None] | None = None,
        langfuse_parent: Any = None,
    ) -> tuple[list[DocumentChunk], DocumentEntityIndex]:
        """
        Extract entities from all chunks and return annotated chunks + document index.

        For each chunk:
          1. Calls the Light model to extract entity names as JSON
          2. Normalises extracted names against known_values where applicable
          3. Populates chunk.metadata.entity_mentions with the results

        Then aggregates all per-chunk results into a DocumentEntityIndex.

        On per-chunk failure (API error, malformed JSON), logs a warning and
        continues — ingestion is never blocked by entity extraction.

        Args:
            chunks:      All chunks for one document, in ingestion order.
            on_progress: Optional callback(completed, total) called after each
                         chunk. Used by IngestionService to update the progress bar.

        Returns:
            (annotated_chunks, document_entity_index) where annotated_chunks is
            the same list with entity_mentions populated on each chunk's metadata.
        """
        if not chunks:
            return chunks, DocumentEntityIndex(
                document_id="",
                entities=[],
                extracted_at=datetime.now(timezone.utc).isoformat(),
            )

        document_id = chunks[0].metadata.document_id
        chunk_results: list[ChunkEntityMentions] = []

        for i, chunk in enumerate(chunks):
            try:
                raw = self._extract_chunk(chunk, langfuse_parent=langfuse_parent)
                mentions = self._raw_to_mentions(raw)
                # Populate chunk metadata — stored in ChromaDB for future query routing
                chunk.metadata.entity_mentions = {
                    etype: [m.name for m in ms]
                    for etype, ms in self._group_by_type(mentions).items()
                    if ms  # omit empty types to keep metadata compact
                }
                chunk_results.append(ChunkEntityMentions(
                    chunk_id=chunk.metadata.chunk_id,
                    document_id=document_id,
                    page_numbers=chunk.metadata.page_numbers,
                    doc_page_numbers=chunk.metadata.doc_page_numbers,
                    mentions=mentions,
                ))
            except Exception as exc:
                logger.warning(
                    "EntityExtractor: skipping chunk %s — %s: %s",
                    chunk.metadata.chunk_id,
                    type(exc).__name__,
                    exc,
                )
                # Leave entity_mentions as None (unextracted) rather than {}
                # so callers can distinguish "not run" from "ran and found nothing"
                chunk_results.append(ChunkEntityMentions(
                    chunk_id=chunk.metadata.chunk_id,
                    document_id=document_id,
                    page_numbers=chunk.metadata.page_numbers,
                    doc_page_numbers=chunk.metadata.doc_page_numbers,
                    mentions=[],
                ))

            if on_progress:
                on_progress(i + 1, len(chunks))

        index = self._aggregate(document_id, chunk_results)
        logger.info(
            "EntityExtractor: document %s — %d unique entities across %d types",
            document_id,
            len(index.entities),
            len({e.entity_type for e in index.entities}),
        )
        return chunks, index

    # ── Private helpers ────────────────────────────────────────────────────────

    def _extract_chunk(
        self, chunk: DocumentChunk, langfuse_parent: Any = None,
    ) -> dict[str, list[str]]:
        """
        Run a single Light model call and return the raw extraction dict.

        Applies a 5-minute cache_control breakpoint on the system message so
        the taxonomy prompt is cached for the full ingestion job. Costs and
        token usage are recorded via cost_tracker under "entity_extraction".

        Args:
            chunk:           The chunk whose text will be analysed.
            langfuse_parent: Optional Langfuse span to nest a generation under.

        Returns:
            Dict mapping entity_type_id -> list of extracted name strings.

        Raises:
            Any exception from litellm (network error, rate limit, etc.).
            Callers catch and log these — do not handle here.
        """
        messages = [
            {
                "role": "system",
                "content": [{
                    "type": "text",
                    "text": self._system_prompt,
                    "cache_control": _CACHE_CONTROL_5M,
                }],
            },
            {
                "role": "user",
                "content": (
                    "Extract entities from this document excerpt:\n\n"
                    f"---\n{chunk.text}\n---"
                ),
            },
        ]

        generation = None
        if langfuse_parent:
            try:
                generation = langfuse_parent.start_observation(
                    as_type="generation",
                    name="entity_extraction",
                    model=langfuse_model_name(self._model),
                    input={"chunk_id": chunk.metadata.chunk_id, "text_length": len(chunk.text)},
                    metadata={"call_type": "entity_extraction"},
                )
            except Exception:
                logger.debug("Langfuse generation span creation failed", exc_info=True)

        for attempt in range(_MAX_RETRIES):
            try:
                response = litellm.completion(model=self._model, messages=messages)
                break
            except litellm.RateLimitError:
                if attempt == _MAX_RETRIES - 1:
                    raise
                delay = _RETRY_BASE_DELAY * (2 ** attempt) + random.uniform(0, 2)
                logger.warning(
                    "EntityExtractor: rate limit on chunk %s (attempt %d/%d), retrying in %.1fs",
                    chunk.metadata.chunk_id, attempt + 1, _MAX_RETRIES, delay,
                )
                time.sleep(delay)
        if response.usage:
            cost_tracker.record(
                response.usage,
                model=self._model,
                call_type=CALL_TYPE_ENTITY_EXTRACTION,
            )
        content: str = response.choices[0].message.content or ""
        result = self._parse_response(content, chunk.metadata.chunk_id)

        if generation:
            try:
                entity_count = sum(len(v) for v in result.values())
                generation.update(
                    output={"entity_count": entity_count},
                    usage_details=build_langfuse_usage(response.usage),
                    cost_details=build_langfuse_cost(response.usage, self._model),
                    metadata=build_cache_metadata(response.usage),
                ).end()
            except Exception:
                logger.debug("Langfuse generation span update failed", exc_info=True)

        return result

    def _parse_response(
        self, response: str, chunk_id: str
    ) -> dict[str, list[str]]:
        """
        Parse the LLM response string into a dict of entity_type -> list[str].

        Strips markdown code fences that some models emit. On JSON parse failure
        or unexpected structure, logs a warning and returns empty lists for all
        entity types — never raises.

        Args:
            response: Raw string returned by the LLM.
            chunk_id: Used in warning messages only.

        Returns:
            Dict with one key per entity type from the taxonomy. Values are
            lists of entity name strings; unknown keys from the model are ignored.
        """
        text = response.strip()
        # Some models wrap JSON in ```json ... ``` fences
        if text.startswith("```"):
            text = "\n".join(
                line for line in text.splitlines()
                if not line.startswith("```")
            ).strip()
        # Some models append explanatory text after the closing brace, causing
        # "Extra data" JSONDecodeError. Slice out just the outermost {...} block.
        # rfind('}') is safe here because the expected response is a single flat
        # object with no nested closing braces that would confuse it.
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            text = text[start : end + 1]

        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            logger.warning(
                "EntityExtractor: chunk %s — JSON parse error (%s); returning empty",
                chunk_id,
                exc,
            )
            return {et["id"]: [] for et in self._entity_types}

        result: dict[str, list[str]] = {}
        for et in self._entity_types:
            eid = et["id"]
            raw_list = parsed.get(eid, [])
            if not isinstance(raw_list, list):
                logger.debug(
                    "EntityExtractor: chunk %s — %r is not a list, skipping",
                    chunk_id,
                    eid,
                )
                result[eid] = []
                continue
            result[eid] = [v for v in raw_list if isinstance(v, str) and v.strip()]

        return result

    def _normalize(self, entity_type: str, raw_name: str) -> str | None:
        """
        Return the canonical name for raw_name if found in the known_values lookup.

        For open-ended types (facilities, locations) or unrecognised values,
        returns None — the raw extracted name is used as-is.

        Args:
            entity_type: The entity_type id (e.g. "class_i_areas").
            raw_name:    The name string as extracted by the LLM.

        Returns:
            Canonical name string, or None if no match.
        """
        lookup = self._known_values_lookup.get(entity_type)
        if lookup is None:
            return None
        return lookup.get(raw_name.lower())

    def _raw_to_mentions(self, raw: dict[str, list[str]]) -> list[EntityMention]:
        """Convert a raw extraction dict to a list of EntityMention objects."""
        mentions: list[EntityMention] = []
        for entity_type, names in raw.items():
            for name in names:
                mentions.append(EntityMention(
                    name=name,
                    entity_type=entity_type,
                    normalized_name=self._normalize(entity_type, name),
                ))
        return mentions

    def _group_by_type(
        self, mentions: list[EntityMention]
    ) -> dict[str, list[EntityMention]]:
        """Group a flat list of EntityMentions by entity_type."""
        groups: dict[str, list[EntityMention]] = defaultdict(list)
        for m in mentions:
            groups[m.entity_type].append(m)
        return dict(groups)

    def _aggregate(
        self,
        document_id: str,
        chunk_results: list[ChunkEntityMentions],
    ) -> DocumentEntityIndex:
        """
        Aggregate per-chunk mentions into a document-level entity index.

        Groups by (entity_type, display_name) where display_name is the
        normalized_name when available, otherwise the raw extracted name.
        Sums mention counts and collects unique page numbers across all chunks.

        Sorted by entity_type ascending, then mention_count descending within
        each type — so the most prominent entities appear first per category.

        Args:
            document_id:   ID of the document these chunks belong to.
            chunk_results: Per-chunk mention lists produced by extract().

        Returns:
            DocumentEntityIndex ready to store in the document registry.
        """
        # (entity_type, display_name) -> (mention_count, set[page_str])
        groups: dict[tuple[str, str], list] = defaultdict(lambda: [0, set()])

        for chunk_mentions in chunk_results:
            # Prefer doc_page_numbers (what the lawyer cites) over PDF page numbers
            if chunk_mentions.doc_page_numbers:
                pages: set[str] = set(chunk_mentions.doc_page_numbers)
            else:
                pages = {str(p) for p in chunk_mentions.page_numbers}

            for mention in chunk_mentions.mentions:
                display_name = mention.normalized_name or mention.name
                key = (mention.entity_type, display_name)
                groups[key][0] += 1
                groups[key][1] |= pages

        entries: list[EntityIndexEntry] = [
            EntityIndexEntry(
                name=name,
                entity_type=entity_type,
                mention_count=count,
                pages=sorted(page_set),
            )
            for (entity_type, name), (count, page_set) in groups.items()
        ]

        entries.sort(key=lambda e: (e.entity_type, -e.mention_count))

        return DocumentEntityIndex(
            document_id=document_id,
            entities=entries,
            extracted_at=datetime.now(timezone.utc).isoformat(),
        )
