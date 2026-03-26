"""
Tests for query/tools/definitions.py

TOOL_DEFINITIONS is the list of function schemas passed to LiteLLM / Claude.
A malformed schema causes silent agent failures at runtime, so validating the
structure here catches regressions early.

Tests cover:
  - All expected tools are present
  - Each tool has the required OpenAI function schema structure
  - Parameter schemas are valid (type=object, properties is a dict, required is a list)
  - The cache_control field is only on the last tool (finish_research)
  - Every required parameter is declared in properties
  - No duplicate tool names
"""

import pytest

from query.tools.definitions import TOOL_DEFINITIONS

# ── Constants ──────────────────────────────────────────────────────────────────

EXPECTED_TOOL_NAMES = {
    "query_documents",
    "query_section",
    "calculate",
    "get_document_sections",
    "list_entities",
    "get_pages",
    "get_surrounding_context",
    "finish_research",
}


# ── Structure validation helpers ───────────────────────────────────────────────


def _get_tool(name: str) -> dict:
    """Return the tool definition with the given name, or raise if not found."""
    matches = [t for t in TOOL_DEFINITIONS if t.get("function", {}).get("name") == name]
    assert matches, f"Tool '{name}' not found in TOOL_DEFINITIONS"
    return matches[0]


# ── Basic structure ────────────────────────────────────────────────────────────


def test_tool_definitions_is_list():
    assert isinstance(TOOL_DEFINITIONS, list)
    assert len(TOOL_DEFINITIONS) > 0


def test_all_expected_tools_present():
    names = {t.get("function", {}).get("name") for t in TOOL_DEFINITIONS}
    assert names == EXPECTED_TOOL_NAMES


def test_no_duplicate_tool_names():
    names = [t.get("function", {}).get("name") for t in TOOL_DEFINITIONS]
    assert len(names) == len(set(names)), "Duplicate tool names in TOOL_DEFINITIONS"


def test_each_tool_has_type_field():
    for tool in TOOL_DEFINITIONS:
        assert "type" in tool, f"Tool missing 'type': {tool}"
        assert tool["type"] == "function"


def test_each_tool_has_function_key():
    for tool in TOOL_DEFINITIONS:
        assert "function" in tool, f"Tool missing 'function': {tool}"
        assert isinstance(tool["function"], dict)


def test_each_function_has_name():
    for tool in TOOL_DEFINITIONS:
        fn = tool["function"]
        assert "name" in fn and isinstance(fn["name"], str) and fn["name"]


def test_each_function_has_description():
    for tool in TOOL_DEFINITIONS:
        fn = tool["function"]
        assert "description" in fn, f"Tool '{fn.get('name')}' missing description"
        assert isinstance(fn["description"], str) and fn["description"]


def test_each_function_has_parameters():
    for tool in TOOL_DEFINITIONS:
        fn = tool["function"]
        assert "parameters" in fn, f"Tool '{fn.get('name')}' missing parameters"
        assert isinstance(fn["parameters"], dict)


def test_each_parameters_has_type_object():
    for tool in TOOL_DEFINITIONS:
        fn = tool["function"]
        params = fn["parameters"]
        assert params.get("type") == "object", (
            f"Tool '{fn['name']}' parameters.type must be 'object', got {params.get('type')!r}"
        )


def test_each_parameters_has_properties():
    for tool in TOOL_DEFINITIONS:
        fn = tool["function"]
        params = fn["parameters"]
        assert "properties" in params, f"Tool '{fn['name']}' missing parameters.properties"
        assert isinstance(params["properties"], dict)


def test_each_parameters_has_required():
    for tool in TOOL_DEFINITIONS:
        fn = tool["function"]
        params = fn["parameters"]
        assert "required" in params, f"Tool '{fn['name']}' missing parameters.required"
        assert isinstance(params["required"], list)


def test_required_fields_are_in_properties():
    """Every name listed in 'required' must be declared in 'properties'."""
    for tool in TOOL_DEFINITIONS:
        fn = tool["function"]
        params = fn["parameters"]
        for field in params.get("required", []):
            assert field in params["properties"], (
                f"Tool '{fn['name']}': required field '{field}' not in properties"
            )


def test_each_property_has_type():
    """Every declared parameter must have a 'type' or '$ref' key."""
    for tool in TOOL_DEFINITIONS:
        fn = tool["function"]
        for prop_name, prop_schema in fn["parameters"]["properties"].items():
            assert isinstance(prop_schema, dict), (
                f"Tool '{fn['name']}' property '{prop_name}' schema must be a dict"
            )
            assert "type" in prop_schema or "$ref" in prop_schema, (
                f"Tool '{fn['name']}' property '{prop_name}' missing 'type'"
            )


# ── Tool-specific checks ───────────────────────────────────────────────────────


def test_query_documents_requires_query():
    tool = _get_tool("query_documents")
    assert "query" in tool["function"]["parameters"]["required"]


def test_query_documents_has_n_results_without_hardcoded_default():
    """n_results must NOT have a hardcoded default — the server-side tier config controls it."""
    tool = _get_tool("query_documents")
    n_results = tool["function"]["parameters"]["properties"]["n_results"]
    assert n_results["type"] == "integer"
    assert "default" not in n_results, "n_results must not hardcode a default; tier config provides it"


def test_query_documents_has_optional_document_id():
    tool = _get_tool("query_documents")
    props = tool["function"]["parameters"]["properties"]
    assert "document_id" in props
    # bundle_id is not exposed as a tool arg — scope is inferred from request context
    assert "bundle_id" not in props
    assert "document_id" not in tool["function"]["parameters"]["required"]


def test_get_document_sections_requires_document_id():
    tool = _get_tool("get_document_sections")
    assert "document_id" in tool["function"]["parameters"]["required"]


def test_list_entities_has_no_required_fields():
    """All list_entities parameters are optional."""
    tool = _get_tool("list_entities")
    assert tool["function"]["parameters"]["required"] == []


def test_list_entities_has_entity_type_and_scoping_params():
    tool = _get_tool("list_entities")
    props = tool["function"]["parameters"]["properties"]
    assert "entity_type" in props
    assert "document_id" in props
    # bundle_id is not exposed as a tool arg — scope is inferred from request context
    assert "bundle_id" not in props


def test_finish_research_has_no_required_fields():
    tool = _get_tool("finish_research")
    assert tool["function"]["parameters"]["required"] == []


def test_finish_research_has_no_properties():
    """finish_research takes no parameters."""
    tool = _get_tool("finish_research")
    assert tool["function"]["parameters"]["properties"] == {}


# ── cache_control placement ────────────────────────────────────────────────────


def test_cache_control_only_on_last_tool():
    """cache_control must be on finish_research (the last tool) to cache all definitions."""
    for i, tool in enumerate(TOOL_DEFINITIONS):
        is_last = i == len(TOOL_DEFINITIONS) - 1
        has_cache = "cache_control" in tool
        if is_last:
            assert has_cache, "Last tool (finish_research) must have cache_control"
        else:
            assert not has_cache, (
                f"Tool '{tool['function']['name']}' at index {i} must not have cache_control — "
                "it must be on the last tool only to cache all definitions together"
            )


def test_cache_control_has_ephemeral_type():
    last_tool = TOOL_DEFINITIONS[-1]
    assert last_tool["cache_control"]["type"] == "ephemeral"


def test_get_pages_requires_document_id_start_page_page_count():
    tool = _get_tool("get_pages")
    required = tool["function"]["parameters"]["required"]
    assert "document_id" in required
    assert "start_page" in required
    assert "page_count" in required


def test_get_pages_page_params_are_integer():
    tool = _get_tool("get_pages")
    props = tool["function"]["parameters"]["properties"]
    assert props["start_page"]["type"] == "integer"
    assert props["page_count"]["type"] == "integer"
    assert props["page_count"]["minimum"] == 1
    assert props["page_count"]["maximum"] == 5


def test_get_surrounding_context_requires_excerpt_number():
    tool = _get_tool("get_surrounding_context")
    assert "excerpt_number" in tool["function"]["parameters"]["required"]


def test_get_surrounding_context_excerpt_number_is_integer():
    tool = _get_tool("get_surrounding_context")
    props = tool["function"]["parameters"]["properties"]
    assert props["excerpt_number"]["type"] == "integer"
