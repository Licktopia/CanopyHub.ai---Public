"""
Tests for app/ingestion/entity_extractor.py.

All tests mock litellm.completion — no real API calls are made.

Structure:
  TestTaxonomyLoading  — taxonomy file loads and module-level state is built correctly
  TestParseResponse    — JSON parsing, fence stripping, malformed input edge cases
  TestNormalize        — canonical name lookup for known / open-ended entity types
  TestAggregate        — mention deduplication, page merging, sort order
  TestExtract          — full extract() loop with mocked litellm

Run: uv run pytest tests/test_entity_extractor.py -v
"""

import json
from unittest.mock import MagicMock, patch

import pytest

import ingestion.entity_extractor as ee_module
from ingestion.entity_extractor import EntityExtractor
from shared.models.schemas import (
    ChunkEntityMentions,
    ChunkMetadata,
    ChunkType,
    DocumentChunk,
    EntityMention,
)


# ── Helpers ────────────────────────────────────────────────────────────────────

def _make_chunk(
    chunk_id: str = "doc1_0001",
    document_id: str = "doc1",
    text: str = "AES Hawaii operates a power plant in Oahu.",
    page_numbers: list[int] | None = None,
    doc_page_numbers: list[str] | None = None,
) -> DocumentChunk:
    return DocumentChunk(
        text=text,
        metadata=ChunkMetadata(
            document_id=document_id,
            document_name="Test SIP",
            chunk_id=chunk_id,
            page_numbers=page_numbers or [1],
            doc_page_numbers=doc_page_numbers or ["1"],
            section_title="Section 1",
            chunk_type=ChunkType.TEXT,
            token_count=50,
        ),
    )


def _make_litellm_response(content: str) -> MagicMock:
    """Build a minimal LiteLLM-style response object."""
    msg = MagicMock()
    msg.content = content
    choice = MagicMock()
    choice.message = msg
    resp = MagicMock()
    resp.choices = [choice]
    resp.usage = None  # skip cost tracking in unit tests
    return resp


def _entity_types() -> list[dict]:
    """Return the default (fallback) entity types list from the module cache."""
    ee_module._load_taxonomy()
    return ee_module._entity_types_cache[""]


def _known_values() -> dict:
    """Return the default known_values lookup from the module cache."""
    ee_module._load_taxonomy()
    return ee_module._known_values_cache[""]


def _system_prompt() -> str:
    """Return the default system prompt from the module cache."""
    ee_module._load_taxonomy()
    return ee_module._system_prompt_cache[""]


def _all_empty_json() -> str:
    """Return a valid extraction JSON with all entity type keys set to empty lists."""
    return json.dumps({et["id"]: [] for et in _entity_types()})


def _json_with(overrides: dict) -> str:
    """Return a valid extraction JSON with the given keys overridden."""
    base = {et["id"]: [] for et in _entity_types()}
    base.update(overrides)
    return json.dumps(base)


def _make_bare_extractor() -> EntityExtractor:
    """Build an EntityExtractor without calling __init__ (skips env + LiteLLM setup)."""
    extractor = EntityExtractor.__new__(EntityExtractor)
    extractor._model = "anthropic/claude-haiku-4-5-20251001"
    ee_module._load_taxonomy()
    extractor._entity_types = ee_module._entity_types_cache[""]
    extractor._known_values_lookup = ee_module._known_values_cache[""]
    extractor._system_prompt = ee_module._system_prompt_cache[""]
    return extractor


def _make_chunk_mentions(
    chunk_id: str,
    mentions: list[EntityMention],
    page_numbers: list[int] | None = None,
    doc_page_numbers: list[str] | None = None,
) -> ChunkEntityMentions:
    return ChunkEntityMentions(
        chunk_id=chunk_id,
        document_id="doc1",
        page_numbers=page_numbers or [1],
        doc_page_numbers=doc_page_numbers,
        mentions=mentions,
    )


# ── Taxonomy Loading ───────────────────────────────────────────────────────────

class TestTaxonomyLoading:
    """Taxonomy file loads and per-program cache is built correctly."""

    def test_entity_types_populated(self):
        assert len(_entity_types()) >= 8

    def test_all_entity_types_have_id(self):
        for et in _entity_types():
            assert "id" in et, f"Entity type missing 'id': {et}"

    def test_known_values_lookup_built_for_pollutants(self):
        assert "pollutants" in _known_values()
        # "so2" (lowercased) should map to the canonical abbreviation
        assert "so2" in _known_values()["pollutants"]

    def test_known_values_lookup_built_for_class_i_areas(self):
        assert "class_i_areas" in _known_values()
        assert len(_known_values()["class_i_areas"]) > 10

    def test_open_ended_types_absent_from_lookup(self):
        assert "facilities" not in _known_values()
        assert "locations" not in _known_values()

    def test_system_prompt_contains_all_entity_type_ids(self):
        prompt = _system_prompt()
        for et in _entity_types():
            assert et["id"] in prompt, (
                f"Entity type '{et['id']}' missing from system prompt"
            )

    def test_system_prompt_contains_json_return_format(self):
        prompt = _system_prompt()
        assert "Return format:" in prompt
        assert '"facilities"' in prompt

    def test_load_taxonomy_is_idempotent(self):
        """Calling _load_taxonomy() twice should not raise or change the cache."""
        ee_module._load_taxonomy()
        count_before = len(ee_module._entity_types_cache[""])
        ee_module._load_taxonomy()
        assert len(ee_module._entity_types_cache[""]) == count_before

    def test_program_specific_taxonomy_loads(self):
        """Loading with a known program should populate the program key in cache."""
        ee_module._load_taxonomy("regional_haze")
        assert "regional_haze" in ee_module._entity_types_cache
        assert len(ee_module._entity_types_cache["regional_haze"]) >= 8


# ── ParseResponse ──────────────────────────────────────────────────────────────

class TestParseResponse:
    """Unit tests for EntityExtractor._parse_response()."""

    def setup_method(self):
        self.extractor = _make_bare_extractor()

    def test_valid_json_parsed_correctly(self):
        result = self.extractor._parse_response(
            _json_with({"facilities": ["AES Hawaii, Inc."]}), "c1"
        )
        assert result["facilities"] == ["AES Hawaii, Inc."]

    def test_markdown_code_fences_stripped(self):
        fenced = "```json\n" + _json_with({"pollutants": ["SO2"]}) + "\n```"
        result = self.extractor._parse_response(fenced, "c1")
        assert result["pollutants"] == ["SO2"]

    def test_malformed_json_returns_all_empty_lists(self):
        result = self.extractor._parse_response("this is not json", "c1")
        for et in _entity_types():
            assert result[et["id"]] == []

    def test_missing_key_defaults_to_empty_list(self):
        """A response that omits some keys still returns empty list for those types."""
        partial = json.dumps({"facilities": ["AES Hawaii"]})
        result = self.extractor._parse_response(partial, "c1")
        assert result["facilities"] == ["AES Hawaii"]
        assert result["pollutants"] == []

    def test_non_list_value_replaced_with_empty_list(self):
        bad = _json_with({"facilities": "AES Hawaii"})  # string instead of list
        result = self.extractor._parse_response(bad, "c1")
        assert result["facilities"] == []

    def test_non_string_items_in_list_filtered_out(self):
        mixed = _json_with({"facilities": ["AES Hawaii", 42, None, "AES Oahu"]})
        result = self.extractor._parse_response(mixed, "c1")
        assert result["facilities"] == ["AES Hawaii", "AES Oahu"]

    def test_whitespace_only_strings_filtered_out(self):
        with_blank = _json_with({"facilities": ["", "   ", "AES Hawaii"]})
        result = self.extractor._parse_response(with_blank, "c1")
        assert result["facilities"] == ["AES Hawaii"]


# ── Normalize ──────────────────────────────────────────────────────────────────

class TestNormalize:
    """Unit tests for EntityExtractor._normalize()."""

    def setup_method(self):
        self.extractor = _make_bare_extractor()

    def test_open_ended_facilities_returns_none(self):
        assert self.extractor._normalize("facilities", "AES Hawaii, Inc.") is None

    def test_open_ended_locations_returns_none(self):
        assert self.extractor._normalize("locations", "Oahu, Hawaii") is None

    def test_pollutant_abbreviation_matched(self):
        assert self.extractor._normalize("pollutants", "SO2") == "SO2"

    def test_pollutant_alias_resolved_to_canonical(self):
        """'sulfur dioxide' is a known alias and should resolve to 'SO2'."""
        assert self.extractor._normalize("pollutants", "sulfur dioxide") == "SO2"

    def test_pollutant_full_name_resolved_to_canonical(self):
        """'Sulfur Dioxide' (full_name) should resolve to 'SO2'."""
        assert self.extractor._normalize("pollutants", "Sulfur Dioxide") == "SO2"

    def test_normalize_is_case_insensitive(self):
        assert self.extractor._normalize("pollutants", "so2") == "SO2"
        assert self.extractor._normalize("pollutants", "SO2") == "SO2"

    def test_class_i_area_exact_match(self):
        result = self.extractor._normalize("class_i_areas", "Hawaii Volcanoes National Park")
        assert result == "Hawaii Volcanoes National Park"

    def test_class_i_area_case_insensitive_match(self):
        result = self.extractor._normalize("class_i_areas", "hawaii volcanoes national park")
        assert result == "Hawaii Volcanoes National Park"

    def test_unknown_value_for_known_type_returns_none(self):
        result = self.extractor._normalize("class_i_areas", "Imaginary Wilderness Area")
        assert result is None

    def test_unknown_entity_type_returns_none(self):
        result = self.extractor._normalize("nonexistent_type", "anything")
        assert result is None


# ── Aggregate ──────────────────────────────────────────────────────────────────

class TestAggregate:
    """Unit tests for EntityExtractor._aggregate()."""

    def setup_method(self):
        self.extractor = _make_bare_extractor()

    def test_empty_input_returns_empty_index(self):
        index = self.extractor._aggregate("doc1", [])
        assert index.document_id == "doc1"
        assert index.entities == []

    def test_extracted_at_timestamp_is_set(self):
        index = self.extractor._aggregate("doc1", [])
        assert index.extracted_at  # non-empty ISO timestamp string

    def test_single_mention_produces_one_entry(self):
        chunk = _make_chunk_mentions(
            "c1",
            [EntityMention(name="AES Hawaii, Inc.", entity_type="facilities")],
            doc_page_numbers=["1"],
        )
        index = self.extractor._aggregate("doc1", [chunk])
        assert len(index.entities) == 1
        assert index.entities[0].name == "AES Hawaii, Inc."
        assert index.entities[0].mention_count == 1
        assert index.entities[0].pages == ["1"]

    def test_same_entity_across_chunks_deduplicated(self):
        """The same entity appearing in 3 chunks → one entry with mention_count=3."""
        mention = EntityMention(name="AES Hawaii, Inc.", entity_type="facilities")
        chunks = [
            _make_chunk_mentions("c1", [mention], doc_page_numbers=["1"]),
            _make_chunk_mentions("c2", [mention], doc_page_numbers=["2"]),
            _make_chunk_mentions("c3", [mention], doc_page_numbers=["3"]),
        ]
        index = self.extractor._aggregate("doc1", chunks)
        entries = [e for e in index.entities if e.name == "AES Hawaii, Inc."]
        assert len(entries) == 1
        assert entries[0].mention_count == 3

    def test_pages_merged_and_deduplicated(self):
        """Pages from all chunks are unioned and sorted; duplicates removed."""
        mention = EntityMention(name="SO2", entity_type="pollutants", normalized_name="SO2")
        chunks = [
            _make_chunk_mentions("c1", [mention], doc_page_numbers=["1"]),
            _make_chunk_mentions("c2", [mention], doc_page_numbers=["3"]),
            _make_chunk_mentions("c3", [mention], doc_page_numbers=["1"]),  # duplicate page
        ]
        index = self.extractor._aggregate("doc1", chunks)
        entry = next(e for e in index.entities if e.name == "SO2")
        assert entry.pages == ["1", "3"]

    def test_normalized_name_used_as_display_name(self):
        """Two raw names that normalize to the same canonical merge into one entry."""
        mentions = [
            EntityMention(name="sulfur dioxide", entity_type="pollutants", normalized_name="SO2"),
            EntityMention(name="SO2", entity_type="pollutants", normalized_name="SO2"),
        ]
        chunk = _make_chunk_mentions("c1", mentions, doc_page_numbers=["1"])
        index = self.extractor._aggregate("doc1", [chunk])
        pollutant_entries = [e for e in index.entities if e.entity_type == "pollutants"]
        assert len(pollutant_entries) == 1
        assert pollutant_entries[0].name == "SO2"
        assert pollutant_entries[0].mention_count == 2

    def test_sort_order_entity_type_asc_then_mention_count_desc(self):
        chunk = _make_chunk_mentions("c1", [
            EntityMention(name="SO2", entity_type="pollutants", normalized_name="SO2"),
            EntityMention(name="SO2", entity_type="pollutants", normalized_name="SO2"),
            EntityMention(name="NOx", entity_type="pollutants", normalized_name="NOx"),
            EntityMention(name="AES Hawaii", entity_type="facilities"),
        ], doc_page_numbers=["1"])
        index = self.extractor._aggregate("doc1", [chunk])
        entity_types = [e.entity_type for e in index.entities]
        # "facilities" < "pollutants" alphabetically
        assert entity_types.index("facilities") < entity_types.index("pollutants")
        # Within pollutants: SO2 (count=2) before NOx (count=1)
        pollutants = [e for e in index.entities if e.entity_type == "pollutants"]
        assert pollutants[0].name == "SO2"
        assert pollutants[1].name == "NOx"

    def test_falls_back_to_pdf_page_numbers_when_no_doc_pages(self):
        """When doc_page_numbers is None, PDF page_numbers are used as strings."""
        mention = EntityMention(name="AES Hawaii", entity_type="facilities")
        chunk = _make_chunk_mentions("c1", [mention], page_numbers=[5], doc_page_numbers=None)
        index = self.extractor._aggregate("doc1", [chunk])
        assert index.entities[0].pages == ["5"]


# ── Extract (full loop) ────────────────────────────────────────────────────────

class TestExtract:
    """Unit tests for EntityExtractor.extract() with mocked litellm.completion."""

    def setup_method(self):
        self.extractor = _make_bare_extractor()

    def test_empty_chunks_returns_empty_index(self):
        chunks, index = self.extractor.extract([])
        assert chunks == []
        assert index.entities == []

    def test_entity_mentions_populated_on_chunk_metadata(self):
        chunk = _make_chunk()
        resp = _make_litellm_response(
            _json_with({"facilities": ["AES Hawaii, Inc."], "pollutants": ["SO2"]})
        )
        with patch("ingestion.entity_extractor.litellm.completion", return_value=resp):
            chunks, _ = self.extractor.extract([chunk])
        assert chunks[0].metadata.entity_mentions is not None
        assert "AES Hawaii, Inc." in chunks[0].metadata.entity_mentions["facilities"]
        assert "SO2" in chunks[0].metadata.entity_mentions["pollutants"]

    def test_empty_entity_types_omitted_from_chunk_metadata(self):
        """entity_mentions should only contain non-empty types to keep metadata compact."""
        chunk = _make_chunk()
        resp = _make_litellm_response(_json_with({"facilities": ["AES Hawaii"]}))
        with patch("ingestion.entity_extractor.litellm.completion", return_value=resp):
            chunks, _ = self.extractor.extract([chunk])
        assert "pollutants" not in chunks[0].metadata.entity_mentions
        assert "class_i_areas" not in chunks[0].metadata.entity_mentions

    def test_document_entity_index_built_from_all_chunks(self):
        chunks = [_make_chunk("doc1_0001"), _make_chunk("doc1_0002")]
        resp = _make_litellm_response(_json_with({"facilities": ["AES Hawaii, Inc."]}))
        with patch("ingestion.entity_extractor.litellm.completion", return_value=resp):
            _, index = self.extractor.extract(chunks)
        assert index.document_id == "doc1"
        assert any(e.name == "AES Hawaii, Inc." for e in index.entities)

    def test_mention_count_accumulates_across_chunks(self):
        chunks = [_make_chunk(f"doc1_{i:04d}", doc_page_numbers=[str(i + 1)]) for i in range(3)]
        resp = _make_litellm_response(_json_with({"facilities": ["AES Hawaii, Inc."]}))
        with patch("ingestion.entity_extractor.litellm.completion", return_value=resp):
            _, index = self.extractor.extract(chunks)
        entry = next(e for e in index.entities if e.name == "AES Hawaii, Inc.")
        assert entry.mention_count == 3

    def test_llm_failure_skips_chunk_without_raising(self):
        chunk = _make_chunk()
        with patch(
            "ingestion.entity_extractor.litellm.completion",
            side_effect=Exception("API error"),
        ):
            chunks, index = self.extractor.extract([chunk])
        assert len(chunks) == 1
        assert index.entities == []

    def test_failed_chunk_entity_mentions_is_none_not_empty_dict(self):
        """None means 'not run'; {} would mean 'ran and found nothing' — they are distinct."""
        chunk = _make_chunk()
        with patch(
            "ingestion.entity_extractor.litellm.completion",
            side_effect=Exception("API error"),
        ):
            chunks, _ = self.extractor.extract([chunk])
        assert chunks[0].metadata.entity_mentions is None

    def test_partial_failure_remaining_chunks_still_processed(self):
        """Chunk 1 fails; chunk 2 succeeds — chunk 2's entities appear in the index."""
        chunks = [_make_chunk("doc1_0001"), _make_chunk("doc1_0002")]
        good_resp = _make_litellm_response(_json_with({"facilities": ["AES Hawaii, Inc."]}))
        with patch(
            "ingestion.entity_extractor.litellm.completion",
            side_effect=[Exception("fail"), good_resp],
        ):
            _, index = self.extractor.extract(chunks)
        assert any(e.name == "AES Hawaii, Inc." for e in index.entities)

    def test_malformed_json_produces_empty_index(self):
        chunk = _make_chunk()
        resp = _make_litellm_response("not valid json at all")
        with patch("ingestion.entity_extractor.litellm.completion", return_value=resp):
            chunks, index = self.extractor.extract([chunk])
        assert index.entities == []

    def test_progress_callback_called_once_per_chunk(self):
        chunks = [_make_chunk(f"doc1_{i:04d}") for i in range(4)]
        resp = _make_litellm_response(_all_empty_json())
        calls: list[tuple[int, int]] = []
        with patch("ingestion.entity_extractor.litellm.completion", return_value=resp):
            self.extractor.extract(chunks, on_progress=lambda done, total: calls.append((done, total)))
        assert calls == [(1, 4), (2, 4), (3, 4), (4, 4)]

    def test_progress_callback_none_does_not_raise(self):
        chunk = _make_chunk()
        resp = _make_litellm_response(_all_empty_json())
        with patch("ingestion.entity_extractor.litellm.completion", return_value=resp):
            self.extractor.extract([chunk], on_progress=None)

    def test_facilities_not_normalized(self):
        """Facility names are open-ended and pass through as-is in the entity index."""
        chunk = _make_chunk()
        resp = _make_litellm_response(_json_with({"facilities": ["AES Hawaii, Inc."]}))
        with patch("ingestion.entity_extractor.litellm.completion", return_value=resp):
            _, index = self.extractor.extract([chunk])
        entry = next(e for e in index.entities if e.entity_type == "facilities")
        assert entry.name == "AES Hawaii, Inc."

    def test_pollutant_alias_normalized_in_index(self):
        """'sulfur dioxide' in the LLM response should appear as 'SO2' in the index."""
        chunk = _make_chunk()
        resp = _make_litellm_response(_json_with({"pollutants": ["sulfur dioxide"]}))
        with patch("ingestion.entity_extractor.litellm.completion", return_value=resp):
            _, index = self.extractor.extract([chunk])
        entry = next(e for e in index.entities if e.entity_type == "pollutants")
        assert entry.name == "SO2"
