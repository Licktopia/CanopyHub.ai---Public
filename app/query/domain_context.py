"""
Domain context for SIP document analysis queries.

Provides two types of context injected into every query prompt:

  1. Global glossary — regulatory terms and definitions shared across all SIP
     documents (BART, Four-Factor Analysis, Class I Area, etc.). Loaded once at
     startup from data/domain/glossary.yaml and cached for the process lifetime.

  2. Document-specific abbreviations — acronyms defined in each document's
     front-matter (e.g. "HRS = Hawaii Revised Statutes"). These are retrieved
     from the document registry at query time via
     ChromaVectorStore.get_documents_abbreviations() and formatted here for
     prompt injection.

Why keep these separate?
  The global glossary covers regulatory boilerplate that applies everywhere.
  Document abbreviations capture state- or document-specific usage that the
  glossary can't anticipate. Together they give Claude enough vocabulary to
  interpret domain jargon without hallucinating definitions.
"""

import logging
from pathlib import Path

import yaml

logger = logging.getLogger(__name__)

# Path to the global glossary YAML, relative to this file's location.
_GLOSSARY_PATH = Path(__file__).parent.parent.parent / "data" / "domain" / "glossary.yaml"

# Module-level cache — loaded once at first call, reused on every query.
_glossary_terms: list[dict] | None = None


# ── Internal loader ────────────────────────────────────────────────────────────

def _load_glossary() -> list[dict]:
    """
    Load glossary terms from disk and cache them.

    Returns the cached list on subsequent calls. Logs a warning and returns an
    empty list if the glossary file is missing, so the rest of the prompt still
    works (degraded mode — Claude relies solely on training knowledge for terms).
    """
    global _glossary_terms
    if _glossary_terms is None:
        if not _GLOSSARY_PATH.exists():
            logger.warning(
                "Glossary file not found at %s — prompts will have no global glossary",
                _GLOSSARY_PATH,
            )
            _glossary_terms = []
        else:
            with _GLOSSARY_PATH.open(encoding="utf-8") as f:
                data = yaml.safe_load(f)
            _glossary_terms = data.get("terms", [])
            logger.info(
                "Loaded %d glossary terms from %s", len(_glossary_terms), _GLOSSARY_PATH
            )
    return _glossary_terms


# ── Public formatting functions ────────────────────────────────────────────────

def format_glossary() -> str:
    """
    Format the global glossary as a plain-text reference block for prompt injection.

    Each term is rendered as a single line:
        TERM (Full Name): definition

    The "(Full Name)" part is omitted when there is no full_name entry.

    Returns:
        Multi-line string ready to embed under "DOMAIN REFERENCE:" in the system
        prompt. Returns an empty string if the glossary is unavailable so callers
        don't have to guard against None.
    """
    terms = _load_glossary()
    if not terms:
        return ""

    lines: list[str] = []
    for entry in terms:
        term: str = entry.get("term", "")
        full_name: str = entry.get("full_name", "")
        definition: str = entry.get("definition", "").strip()

        header = f"{term} ({full_name})" if full_name else term
        lines.append(f"{header}: {definition}")

    return "\n".join(lines)


def format_document_abbreviations(abbreviations: dict[str, str]) -> str:
    """
    Format document-specific abbreviations for prompt injection.

    Entries are sorted alphabetically so the prompt section is stable across
    calls, which matters for reproducibility in evaluation runs.

    Args:
        abbreviations: Merged abbreviation → definition dict. Typically obtained
                       via ChromaVectorStore.get_documents_abbreviations(). May
                       combine abbreviations from multiple documents in a bundle.

    Returns:
        Multi-line string of "ABBREV: definition" lines, sorted alphabetically.
        Returns an empty string if the dict is empty so callers don't need to
        guard against None.
    """
    if not abbreviations:
        return ""

    lines = [
        f"{abbrev}: {definition}"
        for abbrev, definition in sorted(abbreviations.items())
    ]
    return "\n".join(lines)
