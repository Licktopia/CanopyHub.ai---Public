"""
Pre-built query templates for structured SIP document analysis.

Why templates?
  Legal document review follows repeatable patterns. A BART determination
  always needs to address the same four statutory factors; a Four-Factor
  Analysis always addresses the same four reasonable progress factors.
  Pre-built templates capture this structure so the lawyer doesn't have to
  re-type the same extraction checklist for every document.

These are information extraction templates — they help Claude find and
report what the document says. The lawyer applies their own legal reasoning
to that factual output. Templates are shortcuts, not constraints; free-form
queries are equally supported.

Templates are defined in data/domain/templates.yaml — edit that file to
change existing templates or add new ones. No Python changes required.
Restart the server to pick up changes.

Usage:
    rendered = render_template("bart_determination", facility="AES Hawaii")
    message = build_user_message(query="BART summary", sources=chunks,
                                 template_text=rendered)
"""

import logging
from dataclasses import dataclass
from pathlib import Path

import yaml

logger = logging.getLogger(__name__)

_TEMPLATES_PATH = Path(__file__).parent.parent.parent / "data" / "domain" / "templates.yaml"

# Module-level cache — loaded once at first call, reused on every query.
_templates_cache: list["QueryTemplate"] | None = None


# ── Template schema ─────────────────────────────────────────────────────────────


@dataclass
class QueryTemplate:
    """
    A pre-built query template for structured information extraction.

    Attributes:
        template_id:  Unique string identifier (e.g. "bart_determination").
                      Used as the template_key value in QueryRequest.
        name:         Human-readable name shown in the UI template selector.
        description:  One-line description of what the template extracts.
        params:       Names of required template parameters (e.g. ["facility"]).
                      Empty list if the template has no placeholders. Each name
                      must match a {param} placeholder in text.
        text:         The full template text with optional {param} placeholders.
                      Passed to build_user_message() as template_text.
    """

    template_id: str
    name: str
    description: str
    params: list[str]
    text: str


# ── YAML loader ─────────────────────────────────────────────────────────────────


def _load_templates() -> list[QueryTemplate]:
    """
    Load templates from data/domain/templates.yaml.

    Cached at module level after first load so file I/O happens once per
    server process (same pattern as domain_context._load_glossary).

    Raises:
        RuntimeError: If the file is missing or contains no templates.
        KeyError: If a required field (id, name, text) is absent from an entry.
    """
    global _templates_cache
    if _templates_cache is not None:
        return _templates_cache

    if not _TEMPLATES_PATH.exists():
        raise RuntimeError(
            f"Templates file not found: {_TEMPLATES_PATH}\n"
            "Expected at data/domain/templates.yaml relative to the project root."
        )

    with _TEMPLATES_PATH.open(encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}

    raw_list = data.get("templates") or []
    if not raw_list:
        raise RuntimeError(
            f"No templates found in {_TEMPLATES_PATH}. "
            "Add at least one entry under the 'templates:' key."
        )

    templates: list[QueryTemplate] = []
    for entry in raw_list:
        templates.append(
            QueryTemplate(
                template_id=entry["id"],
                name=entry["name"],
                description=entry.get("description", ""),
                params=entry.get("params") or [],
                text=entry["text"],
            )
        )

    _templates_cache = templates
    logger.info("Loaded %d template(s) from %s", len(templates), _TEMPLATES_PATH)
    return _templates_cache


# ── Public API ──────────────────────────────────────────────────────────────────


def get_template(template_id: str) -> QueryTemplate:
    """
    Retrieve a QueryTemplate by its string ID.

    Args:
        template_id: The template's id field as defined in templates.yaml
                     (e.g. "four_factor_analysis", "bart_determination").

    Returns:
        The matching QueryTemplate.

    Raises:
        ValueError: If template_id is not a known template ID.
    """
    templates = _load_templates()
    for t in templates:
        if t.template_id == template_id:
            return t
    valid = ", ".join(t.template_id for t in templates)
    raise ValueError(
        f"Unknown template ID {template_id!r}. Valid IDs: {valid}"
    )


def render_template(template_id: str, **kwargs: str) -> str:
    """
    Render a template by substituting its {param} placeholders.

    Args:
        template_id: The template's id field (e.g. "bart_determination").
        **kwargs:    Placeholder values. Required params are listed in
                     QueryTemplate.params (e.g. facility="AES Hawaii").

    Returns:
        Fully rendered template text, ready to pass as template_text to
        build_user_message().

    Raises:
        ValueError: If template_id is unknown or a required param is missing.

    Example:
        text = render_template("bart_determination", facility="AES Hawaii")
    """
    template = get_template(template_id)
    missing = [p for p in template.params if p not in kwargs]
    if missing:
        raise ValueError(
            f"Template {template.template_id!r} requires params: "
            f"{missing}. Got: {list(kwargs.keys())}"
        )
    return template.text.format(**kwargs)


def list_templates() -> list[QueryTemplate]:
    """
    Return all available templates in the order they appear in templates.yaml.

    Used by the API to populate the UI template selector and by the interactive
    CLI script to display the template menu.
    """
    return _load_templates()
