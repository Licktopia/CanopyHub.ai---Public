"""
Domain context for SIP document analysis queries.

Provides three types of context injected into every query prompt:

  1. Program glossary — regulatory terms and definitions for the specific
     regulatory program (regional_haze, naaqs). Loaded from
     query/domain/programs/{program}/glossary.yaml. Falls back to the global
     query/domain/programs/global/glossary.yaml for programs with no dedicated glossary or when
     program is unspecified.

  2. Program context — a short framing paragraph describing the regulatory
     framework, loaded from query/domain/programs/{program}/prompt_context.txt.
     Injected at the top of the system prompt so Claude knows which program's
     analytical framework applies before reading the glossary.

  3. Document-specific abbreviations — acronyms defined in each document's
     front-matter (e.g. "HRS = Hawaii Revised Statutes"). Retrieved from the
     document registry at query time via
     PGVectorStore.get_documents_abbreviations() and formatted here for
     prompt injection.

Why keep these separate?
  The program glossary covers regulatory boilerplate that applies to all
  documents in the program. Document abbreviations capture state- or
  document-specific usage that the glossary can't anticipate. Together they
  give Claude enough vocabulary to interpret domain jargon without hallucinating
  definitions.
"""

import logging
from pathlib import Path

import yaml

logger = logging.getLogger(__name__)

# Base directory for program-specific domain files.
_PROGRAMS_DIR = Path(__file__).parent / "domain" / "programs"

# Global glossary used when no program-specific file exists.
_FALLBACK_GLOSSARY_PATH = _PROGRAMS_DIR / "global" / "glossary.yaml"

# Module-level caches — keyed by program string (or None for fallback).
_glossary_cache: dict[str | None, list[dict]] = {}
_keyterms_cache: dict[str, list[str]] = {}
_prompt_context_cache: dict[str, str] = {}


# ── Internal loaders ────────────────────────────────────────────────────────────

def _load_glossary(program: str | None) -> list[dict]:
    """
    Load glossary terms for the given program, with caching.

    Resolution order:
      1. query/domain/programs/{program}/glossary.yaml (if program is set and file exists)
      2. query/domain/programs/global/glossary.yaml (global fallback)

    Returns the cached list on subsequent calls. Logs a warning and returns an
    empty list if no glossary file is found, so the rest of the prompt still
    works (degraded mode).
    """
    if program in _glossary_cache:
        return _glossary_cache[program]

    path: Path | None = None
    if program:
        program_slug = program.value if hasattr(program, 'value') else program
        candidate = _PROGRAMS_DIR / program_slug / "glossary.yaml"
        if candidate.exists():
            path = candidate

    if path is None:
        if _FALLBACK_GLOSSARY_PATH.exists():
            path = _FALLBACK_GLOSSARY_PATH
        else:
            logger.warning(
                "No glossary file found for program=%r and no fallback at %s",
                program,
                _FALLBACK_GLOSSARY_PATH,
            )
            _glossary_cache[program] = []
            return []

    with path.open(encoding="utf-8") as f:
        data = yaml.safe_load(f)
    terms = data.get("terms", [])
    _glossary_cache[program] = terms
    logger.info(
        "Loaded %d glossary terms from %s (program=%r)", len(terms), path, program
    )
    return terms


def _load_prompt_context(program: str) -> str:
    """
    Load the program-specific prompt context paragraph, with caching.

    Returns an empty string if no file is found — callers skip the section.
    """
    if program in _prompt_context_cache:
        return _prompt_context_cache[program]

    program_slug = program.value if hasattr(program, 'value') else program
    path = _PROGRAMS_DIR / program_slug / "prompt_context.txt"
    if not path.exists():
        logger.debug("No prompt_context.txt for program=%r at %s", program, path)
        _prompt_context_cache[program] = ""
        return ""

    text = path.read_text(encoding="utf-8").strip()
    _prompt_context_cache[program] = text
    logger.info("Loaded prompt context for program=%r from %s", program, path)
    return text


def _load_keyterms(program: str) -> list[str]:
    """
    Load voice ASR keyterms for the given program, with caching.

    Returns an empty list if no file is found — callers fall back to empty.
    """
    if program in _keyterms_cache:
        return _keyterms_cache[program]

    program_slug = program.value if hasattr(program, 'value') else program
    path = _PROGRAMS_DIR / program_slug / "keyterms.yaml"
    if not path.exists():
        logger.debug("No keyterms.yaml for program=%r at %s", program, path)
        _keyterms_cache[program] = []
        return []

    with path.open(encoding="utf-8") as f:
        data = yaml.safe_load(f)
    keyterms = data.get("keyterms", [])
    _keyterms_cache[program] = keyterms
    logger.info(
        "Loaded %d keyterms for program=%r from %s", len(keyterms), program, path
    )
    return keyterms


# ── Public formatting functions ────────────────────────────────────────────────

def format_glossary(program: str | None = None) -> str:
    """
    Format the domain glossary as a plain-text reference block for prompt injection.

    Loads the program-specific glossary when a program is provided; falls back
    to the shared glossary.yaml for unspecified or unknown programs.

    Each term is rendered as a single line:
        TERM (Full Name): definition

    The "(Full Name)" part is omitted when there is no full_name entry.

    Args:
        program: Regulatory program slug (e.g. "regional_haze", "naaqs").
                 Pass None to use the shared fallback glossary.

    Returns:
        Multi-line string ready to embed under "DOMAIN REFERENCE:" in the system
        prompt. Returns an empty string if no glossary is available.
    """
    terms = _load_glossary(program)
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


def format_program_context(program: str | None) -> str:
    """
    Return the program-specific context paragraph for prompt injection.

    This is a short framing block (1-3 sentences) describing the regulatory
    framework that applies to documents in this bundle. Injected before the
    glossary so Claude knows which program's analytical lens to use.

    Args:
        program: Regulatory program slug (e.g. "regional_haze", "naaqs").
                 Returns an empty string for None or unknown programs.

    Returns:
        Plain-text program context string, or "" if not available.
    """
    if not program:
        return ""
    return _load_prompt_context(program)


def format_keyterms(program: str) -> list[str]:
    """
    Return the list of voice ASR keyterms for the given program.

    Used by voice_api.py to assemble the Deepgram Keyterm Prompting list.

    Args:
        program: Regulatory program slug (e.g. "regional_haze", "naaqs").

    Returns:
        List of keyterm strings loaded from the program's keyterms.yaml.
        Returns an empty list if the file is missing.
    """
    return _load_keyterms(program)


def format_document_abbreviations(abbreviations: dict[str, str]) -> str:
    """
    Format document-specific abbreviations for prompt injection.

    Entries are sorted alphabetically so the prompt section is stable across
    calls, which matters for reproducibility in evaluation runs.

    Args:
        abbreviations: Merged abbreviation → definition dict. Typically obtained
                       via PGVectorStore.get_documents_abbreviations(). May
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
