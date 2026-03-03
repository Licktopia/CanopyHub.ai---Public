"""
Tests for app/query/templates.py

Templates are loaded from data/domain/templates.yaml. Tests verify:
  - list_templates(): returns all templates in YAML order, all fields populated
  - get_template(): success by string ID, unknown ID raises ValueError
  - render_template(): no-param templates, param substitution, missing-param error,
    unknown template_id error
  - Template content: each template covers its expected domain terms and ends
    with a citation instruction
"""

import string
from unittest.mock import patch

import pytest

from services.query.templates import (
    QueryTemplate,
    _load_templates,
    get_template,
    list_templates,
    render_template,
)

# The six IDs defined in templates.yaml, in declaration order.
_EXPECTED_IDS = [
    "four_factor_analysis",
    "bart_determination",
    "reasonable_progress",
    "facility_overview",
    "epa_proposal",
    "response_to_comments",
]
_EXPECTED_TEMPLATE_COUNT = len(_EXPECTED_IDS)


# ── list_templates ─────────────────────────────────────────────────────────────


class TestListTemplates:
    def test_returns_all_templates(self):
        assert len(list_templates()) == _EXPECTED_TEMPLATE_COUNT

    def test_returns_query_template_instances(self):
        for t in list_templates():
            assert isinstance(t, QueryTemplate)

    def test_order_matches_yaml_declaration(self):
        templates = list_templates()
        for template, expected_id in zip(templates, _EXPECTED_IDS):
            assert template.template_id == expected_id

    def test_all_ids_are_strings(self):
        for t in list_templates():
            assert isinstance(t.template_id, str)

    def test_all_have_nonempty_name(self):
        for t in list_templates():
            assert t.name, f"Template {t.template_id!r} has empty name"

    def test_all_have_nonempty_description(self):
        for t in list_templates():
            assert t.description, f"Template {t.template_id!r} has empty description"

    def test_all_have_nonempty_text(self):
        for t in list_templates():
            assert t.text, f"Template {t.template_id!r} has empty text"

    def test_params_is_list(self):
        for t in list_templates():
            assert isinstance(t.params, list)

    def test_all_expected_ids_present(self):
        ids = {t.template_id for t in list_templates()}
        for expected in _EXPECTED_IDS:
            assert expected in ids


# ── get_template ───────────────────────────────────────────────────────────────


class TestGetTemplate:
    def test_get_by_string(self):
        t = get_template("four_factor_analysis")
        assert t.template_id == "four_factor_analysis"

    def test_get_bart_determination(self):
        t = get_template("bart_determination")
        assert t.template_id == "bart_determination"

    def test_all_ids_retrievable(self):
        for id_ in _EXPECTED_IDS:
            t = get_template(id_)
            assert t.template_id == id_

    def test_unknown_id_raises_value_error(self):
        with pytest.raises(ValueError, match="Unknown template ID"):
            get_template("nonexistent_template")

    def test_error_message_lists_valid_ids(self):
        with pytest.raises(ValueError) as exc_info:
            get_template("bad_id")
        assert "four_factor_analysis" in str(exc_info.value)


# ── render_template ────────────────────────────────────────────────────────────


class TestRenderTemplate:
    # ── No-param templates render without kwargs ───────────────────────────

    def test_reasonable_progress_no_params(self):
        result = render_template("reasonable_progress")
        assert isinstance(result, str)
        assert len(result) > 0

    def test_facility_overview_no_params(self):
        result = render_template("facility_overview")
        assert isinstance(result, str)

    def test_epa_proposal_no_params(self):
        result = render_template("epa_proposal")
        assert isinstance(result, str)

    # ── Param substitution ─────────────────────────────────────────────────

    def test_four_factor_facility_substituted(self):
        result = render_template("four_factor_analysis", facility="AES Hawaii")
        assert "AES Hawaii" in result
        assert "{facility}" not in result

    def test_bart_facility_substituted(self):
        result = render_template("bart_determination", facility="GenOn")
        assert "GenOn" in result
        assert "{facility}" not in result

    def test_response_to_comments_topic_substituted(self):
        result = render_template("response_to_comments", topic="BART exemptions")
        assert "BART exemptions" in result
        assert "{topic}" not in result

    # ── Missing required params raise ValueError ───────────────────────────

    def test_four_factor_missing_facility_raises(self):
        with pytest.raises(ValueError, match="facility"):
            render_template("four_factor_analysis")

    def test_bart_missing_facility_raises(self):
        with pytest.raises(ValueError, match="facility"):
            render_template("bart_determination")

    def test_response_to_comments_missing_topic_raises(self):
        with pytest.raises(ValueError, match="topic"):
            render_template("response_to_comments")

    def test_error_names_the_missing_param(self):
        with pytest.raises(ValueError) as exc_info:
            render_template("four_factor_analysis")
        assert "facility" in str(exc_info.value)

    # ── Unknown template_id raises ─────────────────────────────────────────

    def test_unknown_id_raises_value_error(self):
        with pytest.raises(ValueError, match="Unknown template ID"):
            render_template("not_a_template")


# ── Template content ───────────────────────────────────────────────────────────


class TestTemplateContent:
    """Verify each template covers its expected domain content."""

    def test_all_templates_end_with_citation_instruction(self):
        for t in list_templates():
            assert "Cite the exact page" in t.text, (
                f"Template {t.template_id!r} missing citation instruction"
            )

    def test_four_factor_covers_reasonable_progress_factors(self):
        t = get_template("four_factor_analysis")
        assert "reasonable progress factors" in t.text
        assert "emission reduction measures" in t.text

    def test_bart_covers_statutory_factors_and_cost_effectiveness(self):
        t = get_template("bart_determination")
        assert "statutory BART factors" in t.text
        assert "cost-effectiveness" in t.text

    def test_reasonable_progress_covers_rpg_and_urp(self):
        t = get_template("reasonable_progress")
        assert "RPG" in t.text
        assert "URP" in t.text

    def test_facility_overview_covers_multiple_aspects(self):
        t = get_template("facility_overview")
        assert "facilities" in t.text.lower()
        assert "emission limits" in t.text

    def test_epa_proposal_covers_approval_and_findings(self):
        t = get_template("epa_proposal")
        assert "approve or disapprove" in t.text
        assert "findings" in t.text.lower()

    def test_response_to_comments_covers_all_aspects(self):
        t = get_template("response_to_comments")
        assert "comments" in t.text.lower()
        assert "EPA respond" in t.text

    def test_param_templates_contain_placeholder_syntax(self):
        """Templates with declared params must have {param} in their text."""
        for t in list_templates():
            for param in t.params:
                assert f"{{{param}}}" in t.text, (
                    f"Template {t.template_id!r} lists param {param!r} "
                    f"but has no {{{param}}} placeholder in text"
                )

    def test_no_param_templates_have_no_placeholders(self):
        """Templates with no declared params must have no {} in their text."""
        formatter = string.Formatter()
        for t in list_templates():
            if not t.params:
                fields = [
                    fname
                    for _, fname, _, _ in formatter.parse(t.text)
                    if fname is not None
                ]
                assert fields == [], (
                    f"Template {t.template_id!r} has no declared params but "
                    f"text contains placeholders: {fields}"
                )


# ── Loader error handling ──────────────────────────────────────────────────────


class TestLoaderErrors:
    def test_missing_file_raises_runtime_error(self, tmp_path):
        """_load_templates raises RuntimeError when the YAML file is absent."""
        import services.query.templates as mod

        original_cache = mod._templates_cache
        original_path = mod._TEMPLATES_PATH
        try:
            mod._templates_cache = None
            mod._TEMPLATES_PATH = tmp_path / "nonexistent.yaml"
            with pytest.raises(RuntimeError, match="not found"):
                mod._load_templates()
        finally:
            mod._templates_cache = original_cache
            mod._TEMPLATES_PATH = original_path

    def test_empty_templates_list_raises_runtime_error(self, tmp_path):
        """_load_templates raises RuntimeError when templates: [] in YAML."""
        import services.query.templates as mod

        f = tmp_path / "templates.yaml"
        f.write_text("templates: []\n")

        original_cache = mod._templates_cache
        original_path = mod._TEMPLATES_PATH
        try:
            mod._templates_cache = None
            mod._TEMPLATES_PATH = f
            with pytest.raises(RuntimeError, match="No templates"):
                mod._load_templates()
        finally:
            mod._templates_cache = original_cache
            mod._TEMPLATES_PATH = original_path
