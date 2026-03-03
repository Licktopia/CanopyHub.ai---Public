"""
Tests for app/query/domain_context.py

Covers:
  - format_glossary(): loads real glossary YAML, formats entries correctly
  - format_document_abbreviations(): formatting with empty/single/multi inputs
  - Graceful degradation when glossary file is absent
"""

import services.query.domain_context as dc


# ── Helpers ────────────────────────────────────────────────────────────────────

def _reset_cache() -> None:
    """Reset the module-level glossary cache so tests don't bleed into each other."""
    dc._glossary_terms = None


# ── format_glossary ────────────────────────────────────────────────────────────

class TestFormatGlossary:
    def setup_method(self):
        _reset_cache()

    def test_returns_nonempty_string(self):
        """Glossary file exists in the repo — should produce non-empty output."""
        result = dc.format_glossary()
        assert isinstance(result, str)
        assert len(result) > 0

    def test_contains_known_terms(self):
        result = dc.format_glossary()
        # These terms are defined in data/domain/glossary.yaml
        assert "BART" in result
        assert "SIP" in result
        assert "FLM" in result
        assert "RPG" in result

    def test_full_name_included_in_parentheses(self):
        """Terms with a full_name field should show it in parentheses."""
        result = dc.format_glossary()
        # BART has full_name: "Best Available Retrofit Technology"
        assert "BART (Best Available Retrofit Technology)" in result

    def test_term_without_full_name_has_no_empty_parens(self):
        """Terms without a full_name should not produce empty parentheses."""
        result = dc.format_glossary()
        # "Four-Factor Analysis" has no full_name in the YAML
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
        first_cache = dc._glossary_terms
        dc.format_glossary()
        assert dc._glossary_terms is first_cache

    def test_missing_glossary_file_returns_empty_string(self, tmp_path, monkeypatch):
        """Should degrade gracefully when glossary.yaml is missing."""
        monkeypatch.setattr(dc, "_GLOSSARY_PATH", tmp_path / "nonexistent.yaml")
        _reset_cache()
        result = dc.format_glossary()
        assert result == ""

    def test_empty_terms_list_returns_empty_string(self, tmp_path, monkeypatch):
        """A glossary YAML with an empty terms list should return empty string."""
        glossary_file = tmp_path / "glossary.yaml"
        glossary_file.write_text("terms: []\n", encoding="utf-8")
        monkeypatch.setattr(dc, "_GLOSSARY_PATH", glossary_file)
        _reset_cache()
        result = dc.format_glossary()
        assert result == ""

    def test_custom_glossary_formats_correctly(self, tmp_path, monkeypatch):
        """Custom YAML with known content should produce the expected output."""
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
        monkeypatch.setattr(dc, "_GLOSSARY_PATH", glossary_file)
        _reset_cache()
        result = dc.format_glossary()
        lines = result.splitlines()
        assert lines[0] == "BART (Best Available Retrofit Technology): Required for major sources."
        assert lines[1] == "SIP: State plan submitted to EPA."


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
