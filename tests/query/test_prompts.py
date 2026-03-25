"""
Tests for app/query/prompts.py

Covers:
  - format_chunks_for_prompt(): empty list, single chunk, multiple chunks,
    page number formatting variants
  - build_user_message(): with raw query and sources
"""

import pytest

from shared.models.schemas import ChunkType, QualityTier, SourceChunk, ProgramType
from query.prompts import (
    _format_page_info,
    build_agent_system_prompt,
    build_user_message,
    format_chunks_for_prompt,
    get_continuation_preamble,
    get_final_nudge_prompt,
    get_nudge_prompt,
    parse_research_status,
    strip_suggestions_block,
    _agent_system_prompts,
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

    def test_raw_query_in_output(self):
        result = build_user_message(query="What BART limits apply?", sources=[])
        assert "What BART limits apply?" in result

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


# ── build_agent_system_prompt with ProgramType enum ───────────────────────────
# Guards against path construction bugs where str(ProgramType.X) produces
# 'ProgramType.X' instead of 'x', causing silent fallback to the global prompt.

class TestBuildAgentSystemPromptProgram:
    def setup_method(self):
        _agent_system_prompts.clear()

    def test_enum_loads_same_prompt_as_string_regional_haze(self):
        """ProgramType enum must resolve to the same file as the plain string."""
        prompt_enum = build_agent_system_prompt(
            domain_glossary="", quality_tier=QualityTier.FOCUSED,
            program=ProgramType.REGIONAL_HAZE,
        )
        _agent_system_prompts.clear()
        prompt_str = build_agent_system_prompt(
            domain_glossary="", quality_tier=QualityTier.FOCUSED,
            program="regional_haze",
        )
        assert prompt_enum == prompt_str

    def test_enum_loads_same_prompt_as_string_naaqs(self):
        prompt_enum = build_agent_system_prompt(
            domain_glossary="", quality_tier=QualityTier.FOCUSED,
            program=ProgramType.NAAQS,
        )
        _agent_system_prompts.clear()
        prompt_str = build_agent_system_prompt(
            domain_glossary="", quality_tier=QualityTier.FOCUSED,
            program="naaqs",
        )
        assert prompt_enum == prompt_str

    def test_enum_resolves_to_program_file_not_global(self, tmp_path, monkeypatch):
        """ProgramType enum must load the program-specific file, not global fallback.

        Reproduces the bug where str(ProgramType.REGIONAL_HAZE) produced
        'ProgramType.REGIONAL_HAZE' as a directory name, causing the program
        file check to fail and fall back to global silently.
        """
        import query.prompts as prompts_mod

        # Set up a temp programs dir with distinct regional_haze and global prompts.
        programs_dir = tmp_path / "programs"
        (programs_dir / "regional_haze").mkdir(parents=True)
        (programs_dir / "global").mkdir(parents=True)
        (programs_dir / "regional_haze" / "agent_system_prompt_focused.txt").write_text(
            "PROGRAM_SPECIFIC_PROMPT", encoding="utf-8"
        )
        (programs_dir / "global" / "agent_system_prompt_focused.txt").write_text(
            "GLOBAL_FALLBACK_PROMPT", encoding="utf-8"
        )

        monkeypatch.setattr(prompts_mod, "_AGENT_PROGRAMS_DIR", programs_dir)
        _agent_system_prompts.clear()

        result = build_agent_system_prompt(
            domain_glossary="", quality_tier=QualityTier.FOCUSED,
            program=ProgramType.REGIONAL_HAZE,
        )

        assert "PROGRAM_SPECIFIC_PROMPT" in result, (
            "ProgramType enum resolved to the wrong path — likely str(enum) "
            "produced 'ProgramType.REGIONAL_HAZE' instead of 'regional_haze'"
        )


# ── strip_suggestions_block ──────────────────────────────────────────────────

class TestStripSuggestionsBlock:
    def test_no_block_returns_empty_list(self):
        answer = "The SIP addresses BART for this facility. [Excerpt 1]"
        clean, items = strip_suggestions_block(answer)
        assert clean == answer
        assert items == []

    def test_extracts_bullet_items(self):
        answer = (
            "The facility is subject to BART.\n\n"
            "<suggestions>\n"
            "- The SIP contains a cost analysis on pages 145–152\n"
            "- EPA's RTC addresses three commenters on BART limits\n"
            "</suggestions>"
        )
        clean, items = strip_suggestions_block(answer)
        assert len(items) == 2
        assert "cost analysis" in items[0]
        assert "three commenters" in items[1]

    def test_strips_block_from_answer(self):
        answer = "Answer text.\n\n<suggestions>\n- Suggestion one\n</suggestions>"
        clean, items = strip_suggestions_block(answer)
        assert "<suggestions>" not in clean
        assert "</suggestions>" not in clean
        assert "Answer text." in clean

    def test_handles_bullet_variants(self):
        """Supports both - and • bullet markers."""
        answer = "<suggestions>\n• Item with bullet\n- Item with dash\n</suggestions>"
        clean, items = strip_suggestions_block(answer)
        assert len(items) == 2

    def test_empty_block_returns_empty_list(self):
        answer = "Answer.\n<suggestions>\n</suggestions>"
        clean, items = strip_suggestions_block(answer)
        assert items == []

    def test_case_insensitive(self):
        answer = "Answer.\n<SUGGESTIONS>\n- Item\n</SUGGESTIONS>"
        clean, items = strip_suggestions_block(answer)
        assert len(items) == 1

    def test_preserves_answer_before_and_after(self):
        answer = "Before text.\n<suggestions>\n- Item\n</suggestions>\nAfter text."
        clean, items = strip_suggestions_block(answer)
        assert "Before text." in clean
        assert "After text." in clean


# ── build_agent_system_prompt with suggested_followups ────────────────────────

class TestBuildAgentSystemPromptFollowups:
    def setup_method(self):
        _agent_system_prompts.clear()

    def test_followups_appended_when_true(self):
        prompt = build_agent_system_prompt(
            domain_glossary="", quality_tier=QualityTier.FOCUSED,
            suggested_followups=True,
        )
        assert "FOLLOW-UP SUGGESTIONS" in prompt
        assert "<suggestions>" in prompt

    def test_followups_absent_when_false(self):
        prompt = build_agent_system_prompt(
            domain_glossary="", quality_tier=QualityTier.FOCUSED,
            suggested_followups=False,
        )
        assert "FOLLOW-UP SUGGESTIONS" not in prompt

    def test_followups_absent_by_default(self):
        prompt = build_agent_system_prompt(
            domain_glossary="", quality_tier=QualityTier.FOCUSED,
        )
        assert "FOLLOW-UP SUGGESTIONS" not in prompt


# ── Nudge prompts ─────────────────────────────────────────────────────────────

class TestNudgePrompts:
    def test_nudge_prompt_includes_turn_counts(self):
        result = get_nudge_prompt(turns_used=5, max_turns=8)
        assert "5 of 8" in result
        assert "finish_research" in result

    def test_final_nudge_prompt_includes_turn_counts(self):
        result = get_final_nudge_prompt(turns_used=7, max_turns=8)
        assert "7 of 8" in result
        assert "MUST" in result
        assert "finish_research" in result

    def test_final_nudge_is_stronger_than_regular(self):
        regular = get_nudge_prompt(turns_used=5, max_turns=8)
        final = get_final_nudge_prompt(turns_used=7, max_turns=8)
        assert "FINAL WARNING" in final
        assert "FINAL WARNING" not in regular


# ── parse_research_status tests ────────────────────────────────────────────────

class TestParseResearchStatus:
    def test_with_bullet_gaps(self):
        answer = (
            "Here is the answer.\n\n"
            "<research_status>\n"
            "- Check Appendix B for Unit 3 emission limits\n"
            "- Verify compliance deadline in the Federal Register\n"
            "</research_status>"
        )
        clean, gaps = parse_research_status(answer)
        assert clean == "Here is the answer."
        assert len(gaps) == 2
        assert "Appendix B" in gaps[0]
        assert "Federal Register" in gaps[1]

    def test_none_block(self):
        answer = "Complete answer here.\n\n<research_status>none</research_status>"
        clean, gaps = parse_research_status(answer)
        assert clean == "Complete answer here."
        assert gaps == []

    def test_missing_block(self):
        answer = "Just a normal answer with no research status."
        clean, gaps = parse_research_status(answer)
        assert clean == answer
        assert gaps == []

    def test_empty_block(self):
        answer = "Answer text.\n<research_status>\n</research_status>"
        clean, gaps = parse_research_status(answer)
        assert clean == "Answer text."
        assert gaps == []

    def test_case_insensitive(self):
        answer = "Answer.\n<Research_Status>\n- Gap one\n</Research_Status>"
        clean, gaps = parse_research_status(answer)
        assert clean == "Answer."
        assert len(gaps) == 1


# ── get_continuation_preamble tests ────────────────────────────────────────────

class TestGetContinuationPreamble:
    def test_formats_all_fields(self):
        result = get_continuation_preamble(
            turns_used_prior=8,
            queries_run=["emission limits", "DOH-CAB correspondence"],
            research_gaps=["Check page 95 for detailed response"],
            n_prior_sources=15,
        )
        assert "8 research steps" in result
        assert "Excerpts 1–15" in result
        assert "emission limits" in result
        assert "DOH-CAB correspondence" in result
        assert "Check page 95" in result

    def test_empty_queries(self):
        result = get_continuation_preamble(
            turns_used_prior=3,
            queries_run=[],
            research_gaps=["Some gap"],
            n_prior_sources=5,
        )
        assert "(none)" in result
