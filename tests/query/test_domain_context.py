"""
Tests for query/domain_context.py

Covers:
  - format_glossary(): loads real glossary YAML, formats entries correctly
  - format_glossary(program): loads program-specific glossary
  - format_program_context(): loads program-specific context paragraph
  - format_keyterms(): loads program-specific keyterms
  - format_document_abbreviations(): formatting with empty/single/multi inputs
  - Graceful degradation when files are absent
  - ProgramType enum values (not plain strings) work correctly for all functions
"""

import query.domain_context as dc
from shared.models.schemas import ProgramType


# ── Helpers ────────────────────────────────────────────────────────────────────

def _reset_caches() -> None:
    """Reset module-level caches so tests don't bleed into each other."""
    dc._glossary_cache.clear()
    dc._prompt_context_cache.clear()
    dc._keyterms_cache.clear()


# ── format_glossary (no program — fallback path) ───────────────────────────────

class TestFormatGlossary:
    def setup_method(self):
        _reset_caches()

    def test_returns_nonempty_string(self):
        """Glossary file exists in the repo — should produce non-empty output."""
        result = dc.format_glossary()
        assert isinstance(result, str)
        assert len(result) > 0

    def test_contains_known_terms(self):
        # These terms are defined in the fallback glossary.yaml (regional haze)
        result = dc.format_glossary()
        assert "BART" in result
        assert "SIP" in result
        assert "FLM" in result
        assert "RPG" in result

    def test_full_name_included_in_parentheses(self):
        """Terms with a full_name field should show it in parentheses."""
        result = dc.format_glossary()
        assert "BART (Best Available Retrofit Technology)" in result

    def test_term_without_full_name_has_no_empty_parens(self):
        """Terms without a full_name should not produce empty parentheses."""
        result = dc.format_glossary()
        assert "Four-Factor Analysis:" in result
        assert "Four-Factor Analysis ():" not in result

    def test_each_line_has_colon_separator(self):
        """Every line should be formatted as 'TERM[...]: definition'."""
        result = dc.format_glossary()
        for line in result.splitlines():
            assert ":" in line, f"Missing colon in line: {line!r}"

    def test_cache_is_reused(self):
        """Second call should not reload from disk — the cache object is reused."""
        dc.format_glossary()
        first_cache = dc._glossary_cache.get(None)
        dc.format_glossary()
        assert dc._glossary_cache.get(None) is first_cache

    def test_missing_glossary_file_returns_empty_string(self, tmp_path, monkeypatch):
        """Should degrade gracefully when all glossary files are missing."""
        monkeypatch.setattr(dc, "_FALLBACK_GLOSSARY_PATH", tmp_path / "nonexistent.yaml")
        monkeypatch.setattr(dc, "_PROGRAMS_DIR", tmp_path / "programs")
        _reset_caches()
        result = dc.format_glossary()
        assert result == ""

    def test_empty_terms_list_returns_empty_string(self, tmp_path, monkeypatch):
        """A glossary YAML with an empty terms list should return empty string."""
        glossary_file = tmp_path / "glossary.yaml"
        glossary_file.write_text("terms: []\n", encoding="utf-8")
        monkeypatch.setattr(dc, "_FALLBACK_GLOSSARY_PATH", glossary_file)
        monkeypatch.setattr(dc, "_PROGRAMS_DIR", tmp_path / "programs")
        _reset_caches()
        result = dc.format_glossary()
        assert result == ""

    def test_custom_fallback_glossary_formats_correctly(self, tmp_path, monkeypatch):
        """Custom fallback YAML should produce the expected output."""
        glossary_file = tmp_path / "glossary.yaml"
        glossary_file.write_text(
            "terms:\n"
            "  - term: BART\n"
            "    full_name: Best Available Retrofit Technology\n"
            "    definition: Required for major sources.\n"
            "  - term: SIP\n"
            "    definition: State plan submitted to EPA.\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(dc, "_FALLBACK_GLOSSARY_PATH", glossary_file)
        monkeypatch.setattr(dc, "_PROGRAMS_DIR", tmp_path / "programs")
        _reset_caches()
        result = dc.format_glossary()
        lines = result.splitlines()
        assert lines[0] == "BART (Best Available Retrofit Technology): Required for major sources."
        assert lines[1] == "SIP: State plan submitted to EPA."


# ── format_glossary(program) ───────────────────────────────────────────────────

class TestFormatGlossaryWithProgram:
    def setup_method(self):
        _reset_caches()

    def test_regional_haze_program_returns_nonempty(self):
        """The regional_haze program glossary file should exist and load."""
        result = dc.format_glossary("regional_haze")
        assert len(result) > 0
        assert "BART" in result

    def test_naaqs_program_returns_nonempty(self):
        """The naaqs program glossary file should exist and load."""
        result = dc.format_glossary("naaqs")
        assert len(result) > 0
        assert "NAAQS" in result

    def test_unknown_program_falls_back_to_shared_glossary(self):
        """Unknown program should fall back to the shared glossary.yaml."""
        result = dc.format_glossary("unknown_program")
        # Falls back to the shared glossary which contains BART
        assert "BART" in result

    def test_program_specific_glossary_uses_program_dir(self, tmp_path, monkeypatch):
        """When a program-specific file exists, it should be preferred over fallback."""
        programs_dir = tmp_path / "programs"
        rh_dir = programs_dir / "regional_haze"
        rh_dir.mkdir(parents=True)
        glossary_file = rh_dir / "glossary.yaml"
        glossary_file.write_text(
            "terms:\n"
            "  - term: TESTTERM\n"
            "    definition: Program-specific test term.\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(dc, "_PROGRAMS_DIR", programs_dir)
        monkeypatch.setattr(dc, "_FALLBACK_GLOSSARY_PATH", tmp_path / "fallback.yaml")
        _reset_caches()
        result = dc.format_glossary("regional_haze")
        assert "TESTTERM" in result

    def test_program_caches_separately_from_none(self):
        """Program-specific glossary should be cached under its own key."""
        dc.format_glossary()
        dc.format_glossary("regional_haze")
        assert None in dc._glossary_cache
        assert "regional_haze" in dc._glossary_cache


# ── format_program_context ─────────────────────────────────────────────────────

class TestFormatProgramContext:
    def setup_method(self):
        _reset_caches()

    def test_regional_haze_returns_nonempty(self):
        result = dc.format_program_context("regional_haze")
        assert len(result) > 0
        assert "Regional Haze" in result

    def test_naaqs_returns_nonempty(self):
        result = dc.format_program_context("naaqs")
        assert len(result) > 0
        assert "NAAQS" in result

    def test_none_returns_empty(self):
        assert dc.format_program_context(None) == ""

    def test_unknown_program_returns_empty(self):
        result = dc.format_program_context("nonexistent_program")
        assert result == ""


# ── format_keyterms ────────────────────────────────────────────────────────────

class TestFormatKeyterms:
    def setup_method(self):
        _reset_caches()

    def test_regional_haze_returns_list(self):
        result = dc.format_keyterms("regional_haze")
        assert isinstance(result, list)
        assert len(result) > 0
        assert "BART" in result

    def test_naaqs_returns_list(self):
        result = dc.format_keyterms("naaqs")
        assert isinstance(result, list)
        assert len(result) > 0
        assert "NAAQS" in result

    def test_unknown_program_returns_empty_list(self):
        result = dc.format_keyterms("unknown_program")
        assert result == []


# ── format_document_abbreviations ─────────────────────────────────────────────

class TestFormatDocumentAbbreviations:
    def test_empty_dict_returns_empty_string(self):
        assert dc.format_document_abbreviations({}) == ""

    def test_single_entry(self):
        result = dc.format_document_abbreviations({"HRS": "Hawaii Revised Statutes"})
        assert result == "HRS: Hawaii Revised Statutes"

    def test_multiple_entries_sorted_alphabetically(self):
        result = dc.format_document_abbreviations({
            "NOx": "Nitrogen Oxides",
            "CAA": "Clean Air Act",
            "SO2": "Sulfur Dioxide",
        })
        lines = result.splitlines()
        assert lines[0].startswith("CAA")
        assert lines[1].startswith("NOx")
        assert lines[2].startswith("SO2")

    def test_each_line_has_colon_separator(self):
        result = dc.format_document_abbreviations({
            "EPA": "Environmental Protection Agency",
            "SIP": "State Implementation Plan",
        })
        for line in result.splitlines():
            assert ": " in line, f"Missing ': ' in line: {line!r}"

    def test_no_trailing_newline(self):
        result = dc.format_document_abbreviations({"EPA": "Environmental Protection Agency"})
        assert not result.endswith("\n")

    def test_line_count_matches_entry_count(self):
        abbreviations = {"A": "Alpha", "B": "Beta", "C": "Charlie"}
        result = dc.format_document_abbreviations(abbreviations)
        assert len(result.splitlines()) == 3


# ── ProgramType enum inputs (not plain strings) ────────────────────────────────
# Production code passes ProgramType enum values, not plain strings.
# These tests ensure enum inputs resolve to the correct program files,
# catching path construction bugs where str(enum) != enum.value.

class TestProgramTypeEnumInputs:
    """Verify all domain_context functions accept ProgramType enums correctly.

    The bug this guards against: using a ProgramType enum directly in a
    pathlib path join produces 'ProgramType.REGIONAL_HAZE' as the directory
    name instead of 'regional_haze', causing silent fallback to global files.
    """

    def setup_method(self):
        _reset_caches()

    def test_format_glossary_with_enum_loads_program_file(self):
        """ProgramType enum should load regional_haze glossary, not global."""
        result_enum = dc.format_glossary(ProgramType.REGIONAL_HAZE)
        result_str = dc.format_glossary("regional_haze")
        assert result_enum == result_str
        assert len(result_enum) > 0

    def test_format_glossary_naaqs_enum(self):
        result_enum = dc.format_glossary(ProgramType.NAAQS)
        result_str = dc.format_glossary("naaqs")
        assert result_enum == result_str
        assert "NAAQS" in result_enum

    def test_format_program_context_with_enum(self):
        result_enum = dc.format_program_context(ProgramType.REGIONAL_HAZE)
        result_str = dc.format_program_context("regional_haze")
        assert result_enum == result_str
        assert len(result_enum) > 0

    def test_format_keyterms_with_enum(self):
        result_enum = dc.format_keyterms(ProgramType.REGIONAL_HAZE)
        result_str = dc.format_keyterms("regional_haze")
        assert result_enum == result_str
        assert len(result_enum) > 0
