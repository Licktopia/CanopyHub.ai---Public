"""
Tests for app/query/prompts.py

Covers:
  - build_system_prompt(): correct assembly with/without abbreviations
  - format_chunks_for_prompt(): empty list, single chunk, multiple chunks,
    page number formatting variants
  - build_user_message(): with raw query and with template_text override
"""

import pytest

from packages.shared.models.schemas import ChunkType, SourceChunk
from services.query.prompts import (
    _format_page_info,
    build_system_prompt,
    build_user_message,
    format_chunks_for_prompt,
)

# Sentinel so the helper can distinguish "caller didn't pass this" from
# "caller explicitly passed None" — needed for page number tests.
_UNSET = object()


# ── Fixtures ───────────────────────────────────────────────────────────────────

def _make_chunk(
    *,
    chunk_id: str = "doc_0001",
    document_id: str = "doc-123",
    document_name: str = "Hawaii SIP",
    page_numbers: object = _UNSET,
    doc_page_numbers: object = _UNSET,
    section_title: str | None = "Chapter 2",
    text: str = "The state conducted a Four-Factor Analysis for AES Hawaii.",
    chunk_type: ChunkType = ChunkType.TEXT,
) -> SourceChunk:
    return SourceChunk(
        chunk_id=chunk_id,
        document_id=document_id,
        document_name=document_name,
        page_numbers=page_numbers if page_numbers is not _UNSET else [23],  # type: ignore[arg-type]
        doc_page_numbers=doc_page_numbers if doc_page_numbers is not _UNSET else ["8"],  # type: ignore[arg-type]
        section_title=section_title,
        text=text,
        chunk_type=chunk_type,
    )


# ── build_system_prompt ────────────────────────────────────────────────────────

class TestBuildSystemPrompt:
    def test_contains_role_description(self):
        prompt = build_system_prompt(domain_glossary="", document_abbreviations="")
        assert "legal research assistant" in prompt
        assert "Clean Air Act" in prompt

    def test_contains_citation_rules(self):
        prompt = build_system_prompt(domain_glossary="")
        assert "RULES:" in prompt
        assert "[Page X]" in prompt

    def test_glossary_injected(self):
        glossary = "BART (Best Available Retrofit Technology): Required for major sources."
        prompt = build_system_prompt(domain_glossary=glossary)
        assert glossary in prompt

    def test_domain_reference_section_present(self):
        prompt = build_system_prompt(domain_glossary="some glossary text")
        assert "DOMAIN REFERENCE:" in prompt

    def test_empty_glossary_shows_none_placeholder(self):
        prompt = build_system_prompt(domain_glossary="")
        assert "(none)" in prompt

    def test_abbreviations_section_included_when_provided(self):
        prompt = build_system_prompt(
            domain_glossary="glossary",
            document_abbreviations="HRS: Hawaii Revised Statutes",
        )
        assert "DOCUMENT-SPECIFIC ABBREVIATIONS:" in prompt
        assert "HRS: Hawaii Revised Statutes" in prompt

    def test_abbreviations_section_omitted_when_empty(self):
        prompt = build_system_prompt(domain_glossary="glossary", document_abbreviations="")
        assert "DOCUMENT-SPECIFIC ABBREVIATIONS:" not in prompt

    def test_abbreviations_section_omitted_by_default(self):
        prompt = build_system_prompt(domain_glossary="glossary")
        assert "DOCUMENT-SPECIFIC ABBREVIATIONS:" not in prompt

    def test_returns_string(self):
        result = build_system_prompt(domain_glossary="test")
        assert isinstance(result, str)


# ── _format_page_info ──────────────────────────────────────────────────────────

class TestFormatPageInfo:
    def test_with_doc_and_pdf_pages(self):
        chunk = _make_chunk(page_numbers=[23], doc_page_numbers=["8"])
        result = _format_page_info(chunk)
        assert "Page 8" in result
        assert "PDF p.23" in result

    def test_multiple_pages(self):
        chunk = _make_chunk(page_numbers=[23, 24], doc_page_numbers=["8", "9"])
        result = _format_page_info(chunk)
        assert "8, 9" in result
        assert "23, 24" in result

    def test_pdf_only_when_no_doc_pages(self):
        chunk = _make_chunk(page_numbers=[23], doc_page_numbers=None)
        result = _format_page_info(chunk)
        assert "PDF Page 23" in result
        assert "PDF p." not in result  # the "PDF p.X" format is only for the combined case

    def test_empty_when_no_pages(self):
        chunk = _make_chunk(page_numbers=[], doc_page_numbers=None)
        result = _format_page_info(chunk)
        assert result == ""


# ── format_chunks_for_prompt ───────────────────────────────────────────────────

class TestFormatChunksForPrompt:
    def test_empty_list_returns_no_excerpts_message(self):
        result = format_chunks_for_prompt([])
        assert "No document excerpts" in result

    def test_single_chunk_contains_text(self):
        chunk = _make_chunk(text="The state conducted a Four-Factor Analysis.")
        result = format_chunks_for_prompt([chunk])
        assert "The state conducted a Four-Factor Analysis." in result

    def test_single_chunk_contains_document_name(self):
        chunk = _make_chunk(document_name="Hawaii SIP")
        result = format_chunks_for_prompt([chunk])
        assert "Hawaii SIP" in result

    def test_single_chunk_contains_page_info(self):
        chunk = _make_chunk(page_numbers=[23], doc_page_numbers=["8"])
        result = format_chunks_for_prompt([chunk])
        assert "Page 8" in result

    def test_single_chunk_contains_section_title(self):
        chunk = _make_chunk(section_title="Chapter 2: BART Analysis")
        result = format_chunks_for_prompt([chunk])
        assert "Chapter 2: BART Analysis" in result

    def test_section_title_omitted_when_none(self):
        chunk = _make_chunk(section_title=None)
        result = format_chunks_for_prompt([chunk])
        assert "Section:" not in result

    def test_excerpt_numbering(self):
        chunks = [
            _make_chunk(chunk_id="doc_0001", text="First chunk."),
            _make_chunk(chunk_id="doc_0002", text="Second chunk."),
        ]
        result = format_chunks_for_prompt(chunks)
        assert "Excerpt 1" in result
        assert "Excerpt 2" in result

    def test_multiple_chunks_separated_by_divider(self):
        chunks = [
            _make_chunk(chunk_id="doc_0001", text="First."),
            _make_chunk(chunk_id="doc_0002", text="Second."),
        ]
        result = format_chunks_for_prompt(chunks)
        assert "---" in result

    def test_chunk_order_preserved(self):
        """Most relevant chunk (index 0) should appear before less relevant ones."""
        chunks = [
            _make_chunk(chunk_id="doc_0001", text="Top result."),
            _make_chunk(chunk_id="doc_0002", text="Second result."),
        ]
        result = format_chunks_for_prompt(chunks)
        assert result.index("Top result.") < result.index("Second result.")


# ── build_user_message ─────────────────────────────────────────────────────────

class TestBuildUserMessage:
    def test_contains_document_excerpts_header(self):
        result = build_user_message(query="test query", sources=[])
        assert "DOCUMENT EXCERPTS:" in result

    def test_contains_user_query_header(self):
        result = build_user_message(query="What BART limits apply?", sources=[])
        assert "USER QUERY:" in result

    def test_raw_query_used_when_no_template(self):
        result = build_user_message(query="What BART limits apply?", sources=[])
        assert "What BART limits apply?" in result

    def test_template_text_overrides_raw_query(self):
        template = "For facility X, extract: 1. Pollutants addressed..."
        result = build_user_message(
            query="BART summary",
            sources=[],
            template_text=template,
        )
        assert template in result
        # Raw query string should NOT appear as the question when template is provided
        assert "BART summary" not in result.split("USER QUERY:")[1]

    def test_chunks_appear_before_query(self):
        chunk = _make_chunk(text="BART analysis text.")
        result = build_user_message(query="What are the limits?", sources=[chunk])
        excerpts_pos = result.index("DOCUMENT EXCERPTS:")
        query_pos = result.index("USER QUERY:")
        assert excerpts_pos < query_pos

    def test_chunk_text_included_in_output(self):
        chunk = _make_chunk(text="The BART limit is 0.1 lb/MMBtu.")
        result = build_user_message(query="any query", sources=[chunk])
        assert "The BART limit is 0.1 lb/MMBtu." in result
