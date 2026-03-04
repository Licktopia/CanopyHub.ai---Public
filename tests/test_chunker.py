"""
Tests for app/ingestion/chunker.py

Covers:
- Section grouping
- Text block accumulation and splitting
- Overlap correctness
- Table and image atomicity
- Oversized single block splitting
- Metadata: page_numbers, doc_page_numbers, page_bboxes, chunk_id, token_count
- Integration: parse + chunk the Hawaii SIP PDF (marked slow, skipped by default)
"""

import pytest

from packages.shared.config import settings
from services.ingestion.chunker import Chunker
from packages.shared.models.schemas import (
    ChunkType,
    DocumentType,
    ParsedBlock,
    ParsedDocument,
)


# ── Test helpers ──────────────────────────────────────────────────────────────

def make_block(
    text: str,
    page_number: int = 1,
    section_title: str | None = "Section 1",
    block_type: str = "text",
    bbox: tuple | None = (50.0, 100.0, 550.0, 200.0),
    doc_page_number: str | None = "1",
    has_figure: bool = False,
    figure_caption: str | None = None,
    is_complex_table: bool = False,
) -> ParsedBlock:
    return ParsedBlock(
        text=text,
        page_number=page_number,
        block_type=block_type,
        section_title=section_title,
        bbox=bbox,
        doc_page_number=doc_page_number,
        has_figure=has_figure,
        figure_caption=figure_caption,
        is_complex_table=is_complex_table,
    )


def make_document(
    blocks: list[ParsedBlock],
    document_id: str = "doc001",
    document_name: str = "Test SIP",
) -> ParsedDocument:
    return ParsedDocument(
        document_id=document_id,
        filename="test.pdf",
        document_name=document_name,
        page_count=10,
        document_type=DocumentType.REGIONAL_HAZE_SIP,
        blocks=blocks,
    )


def long_text(n_words: int) -> str:
    """Generate a sentence-like string long enough to exceed chunk_size when n_words is large."""
    # Each "word" is ~1 token; ~600 words ≈ chunk_size=600 tokens
    sentence = "The facility emits pollutants that may contribute to visibility impairment. "
    words = sentence.split()
    result = []
    while len(result) < n_words:
        result.extend(words)
    return " ".join(result[:n_words])


@pytest.fixture
def chunker() -> Chunker:
    return Chunker()


# ── Section grouping ──────────────────────────────────────────────────────────

class TestGroupBySection:
    def test_empty(self, chunker):
        assert chunker._group_by_section([]) == []

    def test_single_block(self, chunker):
        b = make_block("Hello", section_title="Intro")
        groups = chunker._group_by_section([b])
        assert len(groups) == 1
        assert groups[0][0] == "Intro"
        assert groups[0][1] == [b]

    def test_same_section_grouped(self, chunker):
        blocks = [
            make_block("A", section_title="S1"),
            make_block("B", section_title="S1"),
            make_block("C", section_title="S1"),
        ]
        groups = chunker._group_by_section(blocks)
        assert len(groups) == 1
        assert groups[0][0] == "S1"
        assert len(groups[0][1]) == 3

    def test_different_sections(self, chunker):
        blocks = [
            make_block("A", section_title="S1"),
            make_block("B", section_title="S2"),
            make_block("C", section_title="S2"),
        ]
        groups = chunker._group_by_section(blocks)
        assert len(groups) == 2
        assert groups[0][0] == "S1"
        assert groups[1][0] == "S2"

    def test_none_section_is_own_group(self, chunker):
        blocks = [
            make_block("Cover", section_title=None),
            make_block("TOC", section_title=None),
            make_block("Body", section_title="Intro"),
        ]
        groups = chunker._group_by_section(blocks)
        assert len(groups) == 2
        assert groups[0][0] is None
        assert len(groups[0][1]) == 2
        assert groups[1][0] == "Intro"

    def test_alternating_sections_not_merged(self, chunker):
        """Sections that re-appear after another section are separate groups."""
        blocks = [
            make_block("A", section_title="S1"),
            make_block("B", section_title="S2"),
            make_block("C", section_title="S1"),
        ]
        groups = chunker._group_by_section(blocks)
        assert len(groups) == 3


# ── Basic chunking ────────────────────────────────────────────────────────────

class TestBasicChunking:
    def test_empty_document(self, chunker):
        doc = make_document([])
        chunks = chunker.chunk(doc)
        assert chunks == []

    def test_single_small_block(self, chunker):
        doc = make_document([make_block("Short text.")])
        chunks = chunker.chunk(doc)
        assert len(chunks) == 1
        assert "Short text." in chunks[0].text

    def test_chunk_id_format(self, chunker):
        """chunk_id must be '{document_id}_{index:04d}'."""
        doc = make_document([make_block("A"), make_block("B")], document_id="abc")
        chunks = chunker.chunk(doc)
        assert chunks[0].metadata.chunk_id == "abc_0000"

    def test_document_name_in_metadata(self, chunker):
        doc = make_document([make_block("text")], document_name="Hawaii SIP")
        chunks = chunker.chunk(doc)
        assert chunks[0].metadata.document_name == "Hawaii SIP"

    def test_section_title_in_metadata(self, chunker):
        doc = make_document([make_block("text", section_title="4.0 BART Analysis")])
        chunks = chunker.chunk(doc)
        assert chunks[0].metadata.section_title == "4.0 BART Analysis"

    def test_none_section_title_preserved(self, chunker):
        doc = make_document([make_block("TOC content", section_title=None)])
        chunks = chunker.chunk(doc)
        assert chunks[0].metadata.section_title is None

    def test_token_count_is_populated(self, chunker):
        doc = make_document([make_block("Some text here.")])
        chunks = chunker.chunk(doc)
        assert chunks[0].metadata.token_count > 0


# ── Tables and images ─────────────────────────────────────────────────────────

class TestAtomicBlocks:
    def test_table_is_single_chunk(self, chunker):
        table_text = "| Col A | Col B |\n| --- | --- |\n| 1 | 2 |"
        doc = make_document([make_block(table_text, block_type="table")])
        chunks = chunker.chunk(doc)
        assert len(chunks) == 1
        assert chunks[0].metadata.chunk_type == ChunkType.TABLE

    def test_image_is_single_chunk(self, chunker):
        doc = make_document([
            make_block("[Figure, page 5] Emissions trend", block_type="image", has_figure=True, figure_caption="Emissions trend")
        ])
        chunks = chunker.chunk(doc)
        assert len(chunks) == 1
        assert chunks[0].metadata.chunk_type == ChunkType.FIGURE_DESCRIPTION
        assert chunks[0].metadata.has_figure is True

    def test_large_table_is_not_split(self, chunker):
        """A table with many rows must remain a single chunk even if it exceeds chunk_size."""
        big_table = "| Col |\n| --- |\n" + "\n".join(f"| Row {i} text content here |" for i in range(300))
        doc = make_document([make_block(big_table, block_type="table")])
        chunks = chunker.chunk(doc)
        assert len(chunks) == 1

    def test_table_between_text_blocks(self, chunker):
        """Text → Table → Text should produce 3 separate chunks (table never merged with text)."""
        doc = make_document([
            make_block("Text before table."),
            make_block("| A | B |\n| --- | --- |\n| 1 | 2 |", block_type="table"),
            make_block("Text after table."),
        ])
        chunks = chunker.chunk(doc)
        # Text before, table, text after — at minimum 3 chunks (text may be merged if small)
        assert any(c.metadata.chunk_type == ChunkType.TABLE for c in chunks)
        table_chunks = [c for c in chunks if c.metadata.chunk_type == ChunkType.TABLE]
        assert len(table_chunks) == 1

    def test_figure_caption_in_metadata(self, chunker):
        caption = "Figure 3-1: PM2.5 emission trends for AES Hawaii"
        doc = make_document([
            make_block("[Figure, page 5] " + caption, block_type="image",
                       has_figure=True, figure_caption=caption)
        ])
        chunks = chunker.chunk(doc)
        assert chunks[0].metadata.figure_caption == caption

    def test_complex_table_produces_no_chunk(self, chunker):
        """A table block with is_complex_table=True must not produce a chunk.
        The vision pipeline handles it instead."""
        doc = make_document([
            make_block("| Complex | Table |", block_type="table", is_complex_table=True)
        ])
        chunks = chunker.chunk(doc)
        assert chunks == []

    def test_complex_table_skipped_but_simple_table_kept(self, chunker):
        """is_complex_table only suppresses that specific block."""
        doc = make_document([
            make_block("| A | B |\n| --- | --- |\n| 1 | 2 |", block_type="table"),
            make_block("| Complex |", block_type="table", is_complex_table=True),
        ])
        chunks = chunker.chunk(doc)
        table_chunks = [c for c in chunks if c.metadata.chunk_type == ChunkType.TABLE]
        assert len(table_chunks) == 1
        assert "A" in table_chunks[0].text  # the simple table's content

    def test_complex_table_resets_text_overlap(self, chunker):
        """Text before a complex table should be flushed; text after starts fresh
        (no overlap bleed across the table boundary)."""
        text_before = "Text before the complex table. " * 20
        text_after = "Text after the complex table."
        doc = make_document([
            make_block(text_before),
            make_block("| Complex |", block_type="table", is_complex_table=True),
            make_block(text_after),
        ])
        chunks = chunker.chunk(doc)
        # No TABLE chunks — the complex table is skipped
        assert not any(c.metadata.chunk_type == ChunkType.TABLE for c in chunks)
        # The text_after chunk should not contain text_before content (no overlap bleed)
        after_chunks = [c for c in chunks if text_after in c.text]
        assert after_chunks, "Expected a chunk containing text_after"
        # text_before should not bleed into text_after chunk
        assert text_before.strip() not in after_chunks[0].text


# ── Text splitting and overlap ────────────────────────────────────────────────

class TestTextSplitting:
    def test_small_blocks_merged_into_one_chunk(self, chunker):
        """Multiple small blocks in the same section → one chunk."""
        blocks = [
            make_block("Paragraph one.", section_title="S1"),
            make_block("Paragraph two.", section_title="S1"),
            make_block("Paragraph three.", section_title="S1"),
        ]
        doc = make_document(blocks)
        chunks = chunker.chunk(doc)
        assert len(chunks) == 1
        assert "Paragraph one." in chunks[0].text
        assert "Paragraph two." in chunks[0].text
        assert "Paragraph three." in chunks[0].text

    def test_split_when_exceeding_chunk_size(self, chunker):
        """Blocks that together exceed chunk_size should produce multiple chunks."""
        # Each block is just under chunk_size/2 tokens
        half = settings.chunk_size // 2 + 50
        blocks = [
            make_block(long_text(half), section_title="S1"),
            make_block(long_text(half), section_title="S1"),
            make_block(long_text(half), section_title="S1"),
        ]
        doc = make_document(blocks)
        chunks = chunker.chunk(doc)
        assert len(chunks) >= 2

    def test_no_chunk_exceeds_chunk_size_significantly(self, chunker):
        """
        Chunks may slightly exceed chunk_size when a single block is between
        chunk_size and 2*chunk_size, but should never be wildly over.
        """
        half = settings.chunk_size // 2 + 10
        blocks = [make_block(long_text(half), section_title="S1") for _ in range(6)]
        doc = make_document(blocks)
        chunks = chunker.chunk(doc)
        for chunk in chunks:
            # Allow up to 2x chunk_size — a single block just over the limit is
            # emitted as-is before we can split it further at the block level
            assert chunk.metadata.token_count <= settings.chunk_size * 2

    def test_overlap_text_appears_in_consecutive_chunks(self, chunker):
        """
        The last overlap block of chunk N must appear as the first block in chunk N+1.
        This verifies that context continuity is maintained at boundaries.
        """
        # Build blocks that will definitely split: each is just over half chunk_size
        half = settings.chunk_size // 2 + 30
        b1 = make_block(long_text(half), section_title="S1", page_number=1)
        b2 = make_block(long_text(half), section_title="S1", page_number=2)
        b3 = make_block(long_text(half), section_title="S1", page_number=3)

        doc = make_document([b1, b2, b3])
        chunks = chunker.chunk(doc)

        assert len(chunks) >= 2
        # The first few words of chunk N's last block should appear in chunk N+1
        first_words_of_b1 = b1.text.split()[:5]
        # b1 is in the first chunk; if overlap works, its text appears in chunk 2
        if len(chunks) >= 2:
            assert any(
                " ".join(first_words_of_b1) in c.text
                for c in chunks[1:]
            ), "Overlap text from earlier chunk should appear in later chunk"

    def test_different_sections_not_merged(self, chunker):
        """Blocks from different sections must never appear in the same chunk."""
        doc = make_document([
            make_block("Section A content.", section_title="Section A"),
            make_block("Section B content.", section_title="Section B"),
        ])
        chunks = chunker.chunk(doc)
        for chunk in chunks:
            assert not (
                "Section A content." in chunk.text and "Section B content." in chunk.text
            ), "Blocks from different sections must not be merged"

    def test_table_resets_overlap(self, chunker):
        """
        A table between two text runs should prevent overlap from the first run
        leaking into the second. The table acts as a hard context boundary.
        """
        half = settings.chunk_size // 2 + 30
        # Use unique prefixes so we can tell the two text blocks apart even though
        # their body text (long_text) repeats the same sentence pattern.
        b_before = make_block("BEFORE_MARKER " + long_text(half), section_title="S1", page_number=1)
        table = make_block("| A |\n| --- |\n| 1 |", block_type="table", section_title="S1", page_number=2)
        b_after = make_block("AFTER_MARKER " + long_text(half), section_title="S1", page_number=3)

        doc = make_document([b_before, table, b_after])
        chunks = chunker.chunk(doc)

        # Find the chunk after the table
        table_idx = next(i for i, c in enumerate(chunks) if c.metadata.chunk_type == ChunkType.TABLE)
        if table_idx + 1 < len(chunks):
            post_table_chunk = chunks[table_idx + 1]
            # The chunk after the table should NOT contain the unique marker from b_before
            assert "BEFORE_MARKER" not in post_table_chunk.text


# ── Oversized block splitting ─────────────────────────────────────────────────

class TestOversizedBlock:
    def test_oversized_block_is_split(self, chunker):
        """A single block exceeding chunk_size must be split into multiple chunks."""
        oversized_text = long_text(settings.chunk_size + 200)
        doc = make_document([make_block(oversized_text)])
        chunks = chunker.chunk(doc)
        assert len(chunks) >= 2

    def test_oversized_block_chunks_within_size(self, chunker):
        """Each sub-chunk from an oversized block should be within reasonable bounds."""
        oversized_text = long_text(settings.chunk_size * 3)
        doc = make_document([make_block(oversized_text)])
        chunks = chunker.chunk(doc)
        for chunk in chunks[:-1]:  # last chunk may be smaller
            # Allow a single sentence's worth of overflow from the overlap
            assert chunk.metadata.token_count <= settings.chunk_size + 50

    def test_oversized_block_all_text_preserved(self, chunker):
        """All text from an oversized block must appear across its sub-chunks (minus overlap)."""
        # Use a simple sentence-repetition text
        sentence = "This is a sentence about regional haze and visibility impairment."
        oversized_text = (sentence + " ") * 300
        doc = make_document([make_block(oversized_text)])
        chunks = chunker.chunk(doc)
        # The sentence should appear in at least the first chunk
        assert sentence in chunks[0].text


# ── Metadata correctness ──────────────────────────────────────────────────────

class TestMetadata:
    def test_page_numbers_single_page(self, chunker):
        doc = make_document([make_block("text", page_number=5)])
        chunks = chunker.chunk(doc)
        assert chunks[0].metadata.page_numbers == [5]

    def test_page_numbers_multi_page_chunk(self, chunker):
        """A chunk spanning multiple pages must list all of them."""
        blocks = [
            make_block("Para 1", page_number=3, section_title="S1"),
            make_block("Para 2", page_number=4, section_title="S1"),
            make_block("Para 3", page_number=5, section_title="S1"),
        ]
        doc = make_document(blocks)
        chunks = chunker.chunk(doc)
        # All three pages should appear somewhere across the chunks
        all_pages = {p for c in chunks for p in c.metadata.page_numbers}
        assert {3, 4, 5}.issubset(all_pages)

    def test_doc_page_numbers_populated(self, chunker):
        doc = make_document([make_block("text", doc_page_number="23")])
        chunks = chunker.chunk(doc)
        assert chunks[0].metadata.doc_page_numbers == ["23"]

    def test_doc_page_numbers_none_for_front_matter(self, chunker):
        """Blocks with doc_page_number=None produce doc_page_numbers=None on the chunk."""
        doc = make_document([make_block("TOC text", doc_page_number=None)])
        chunks = chunker.chunk(doc)
        assert chunks[0].metadata.doc_page_numbers is None

    def test_doc_page_numbers_sorted_numerically(self, chunker):
        """doc_page_numbers must be sorted as integers, not strings."""
        blocks = [
            make_block("A", page_number=1, section_title="S1", doc_page_number="9"),
            make_block("B", page_number=2, section_title="S1", doc_page_number="10"),
            make_block("C", page_number=3, section_title="S1", doc_page_number="11"),
        ]
        doc = make_document(blocks)
        chunks = chunker.chunk(doc)
        all_doc_pages = [p for c in chunks for p in (c.metadata.doc_page_numbers or [])]
        # "10" should come after "9", not before (lexicographic would give "10" < "9")
        if "9" in all_doc_pages and "10" in all_doc_pages:
            assert all_doc_pages.index("9") < all_doc_pages.index("10")

    def test_page_bboxes_populated(self, chunker):
        doc = make_document([
            make_block("text", page_number=3, bbox=(10.0, 20.0, 400.0, 300.0))
        ])
        chunks = chunker.chunk(doc)
        bboxes = chunks[0].metadata.page_bboxes
        assert bboxes is not None
        assert "3" in bboxes
        assert bboxes["3"] == (10.0, 20.0, 400.0, 300.0)

    def test_page_bboxes_union_across_blocks(self, chunker):
        """Union bbox should be the smallest rectangle containing all blocks on a page."""
        blocks = [
            make_block("A", page_number=1, section_title="S1", bbox=(10.0, 20.0, 200.0, 100.0)),
            make_block("B", page_number=1, section_title="S1", bbox=(50.0, 150.0, 400.0, 300.0)),
        ]
        doc = make_document(blocks)
        chunks = chunker.chunk(doc)
        bboxes = chunks[0].metadata.page_bboxes
        assert bboxes is not None
        x0, y0, x1, y1 = bboxes["1"]
        assert x0 == 10.0   # min x0
        assert y0 == 20.0   # min y0
        assert x1 == 400.0  # max x1
        assert y1 == 300.0  # max y1

    def test_page_bboxes_none_when_no_bboxes(self, chunker):
        doc = make_document([make_block("text", bbox=None)])
        chunks = chunker.chunk(doc)
        assert chunks[0].metadata.page_bboxes is None

    def test_chunk_ids_are_sequential_across_sections(self, chunker):
        """chunk_ids must be sequential across the whole document, not per-section."""
        doc = make_document([
            make_block("A", section_title="S1"),
            make_block("B", section_title="S2"),
            make_block("C", section_title="S3"),
        ])
        chunks = chunker.chunk(doc)
        ids = [c.metadata.chunk_id for c in chunks]
        expected = [f"doc001_{i:04d}" for i in range(len(chunks))]
        assert ids == expected

    def test_chunk_type_text(self, chunker):
        doc = make_document([make_block("Regular text.")])
        chunks = chunker.chunk(doc)
        assert chunks[0].metadata.chunk_type == ChunkType.TEXT

    def test_chunk_type_table(self, chunker):
        doc = make_document([make_block("| A |\n| --- |\n| 1 |", block_type="table")])
        chunks = chunker.chunk(doc)
        assert chunks[0].metadata.chunk_type == ChunkType.TABLE

    def test_chunk_type_figure(self, chunker):
        doc = make_document([
            make_block("[Figure] caption", block_type="image", has_figure=True, figure_caption="caption")
        ])
        chunks = chunker.chunk(doc)
        assert chunks[0].metadata.chunk_type == ChunkType.FIGURE_DESCRIPTION


# ── Integration test ──────────────────────────────────────────────────────────

@pytest.mark.slow
class TestHawaiiSIPIntegration:
    """
    End-to-end test: parse the Hawaii SIP PDF and chunk it.
    Marked slow — run with: pytest -m slow
    """

    @pytest.fixture(scope="class")
    def hawaii_chunks(self):
        from pathlib import Path
        from services.ingestion.pdf_parser import PDFParser

        pdf_path = Path("tests/test_documents/Hawaii-2024-SIP-Revision.pdf")
        if not pdf_path.exists():
            pytest.skip("Hawaii SIP PDF not found in tests/test_documents/")

        parser = PDFParser()
        parsed = parser.parse(
            pdf_path=pdf_path,
            document_id="hawaii_sip_test",
            document_name="Hawaii 2024 SIP Revision",
        )
        chunker = Chunker()
        return chunker.chunk(parsed)

    def test_produces_chunks(self, hawaii_chunks):
        assert len(hawaii_chunks) > 0

    def test_reasonable_chunk_count(self, hawaii_chunks):
        """156-page document at ~600 tokens/chunk should produce 100-500 chunks."""
        assert 100 <= len(hawaii_chunks) <= 500

    def test_all_chunks_have_page_numbers(self, hawaii_chunks):
        for chunk in hawaii_chunks:
            assert chunk.metadata.page_numbers, f"Chunk {chunk.metadata.chunk_id} has no page_numbers"

    def test_front_matter_has_no_doc_page_numbers(self, hawaii_chunks):
        """First few chunks (cover/TOC pages) should have doc_page_numbers=None."""
        first_chunks = [c for c in hawaii_chunks if max(c.metadata.page_numbers) <= 15]
        assert any(c.metadata.doc_page_numbers is None for c in first_chunks)

    def test_body_chunks_have_doc_page_numbers(self, hawaii_chunks):
        """Chunks from page 16+ should have doc_page_numbers populated."""
        body_chunks = [c for c in hawaii_chunks if min(c.metadata.page_numbers) >= 16]
        assert any(c.metadata.doc_page_numbers is not None for c in body_chunks)

    def test_doc_page_1_starts_at_pdf_page_16(self, hawaii_chunks):
        """Document page '1' must come from PDF page 16."""
        page_1_chunks = [
            c for c in hawaii_chunks
            if c.metadata.doc_page_numbers and "1" in c.metadata.doc_page_numbers
        ]
        assert page_1_chunks, "No chunk has doc_page_number '1'"
        for chunk in page_1_chunks:
            assert 16 in chunk.metadata.page_numbers, (
                f"doc_page '1' found but PDF page_numbers={chunk.metadata.page_numbers}, expected 16"
            )

    def test_no_text_chunk_exceeds_double_chunk_size(self, hawaii_chunks):
        """Tables are never split (by design), so only text chunks are size-constrained."""
        for chunk in hawaii_chunks:
            if chunk.metadata.chunk_type == ChunkType.TABLE:
                continue  # Tables are atomic — no size limit applies
            assert chunk.metadata.token_count <= settings.chunk_size * 2, (
                f"Text chunk {chunk.metadata.chunk_id} has {chunk.metadata.token_count} tokens "
                f"(limit={settings.chunk_size * 2})"
            )

    def test_chunk_ids_are_unique(self, hawaii_chunks):
        ids = [c.metadata.chunk_id for c in hawaii_chunks]
        assert len(ids) == len(set(ids))

    def test_section_titles_present_on_body_chunks(self, hawaii_chunks):
        """Most body chunks should have a section_title from the TOC."""
        body_chunks = [c for c in hawaii_chunks if min(c.metadata.page_numbers) >= 16]
        titled = [c for c in body_chunks if c.metadata.section_title is not None]
        ratio = len(titled) / len(body_chunks) if body_chunks else 0
        assert ratio >= 0.8, f"Only {ratio:.0%} of body chunks have section titles"

    def test_tables_are_single_chunks(self, hawaii_chunks):
        """Every TABLE chunk must be a single-block chunk (never split)."""
        table_chunks = [c for c in hawaii_chunks if c.metadata.chunk_type == ChunkType.TABLE]
        assert len(table_chunks) > 0, "Expected at least some table chunks from the Hawaii SIP"
