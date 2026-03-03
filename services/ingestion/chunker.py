"""
Chunker module.

Takes a ParsedDocument (output of PDFParser) and produces a list of
DocumentChunks ready for embedding and storage.

Design decisions:
1. Section-aware: consecutive blocks with the same section_title are chunked
   together. Section boundaries are never crossed when splitting.
2. Tables and images are atomic — they are always emitted as a single chunk,
   regardless of size. Splitting a table mid-row destroys its meaning.
3. Text splits happen at block boundaries first. Each block is a paragraph from
   the PDF — a natural semantic unit. Only when a single block exceeds chunk_size
   do we fall back to sentence-boundary splitting within that block.
4. Overlap: the last N tokens (≤ chunk_overlap) of a text run are prepended to
   the next chunk. This ensures retrieval works even when a query term falls at
   a chunk boundary. For block-level splits, we repeat whole blocks; for sentence-
   level splits within oversized blocks, we repeat whole sentences.
5. Token counting uses tiktoken cl100k_base — GPT-4's tokenizer — as a close
   approximation to Claude's. Counts will not be exactly equal, but chunk sizes
   will be within a few percent of the configured target.

Two chunking paths:
- Structured (section_title present): blocks from the same section are grouped
  and split together, respecting section boundaries.
- Flat (section_title=None): same size-based logic, used for front matter
  (table of contents, cover pages) where no section structure was detected.
"""

import logging
import re

import tiktoken

from packages.shared.config import settings
from packages.shared.models.schemas import (
    ChunkMetadata,
    ChunkType,
    DocumentChunk,
    ParsedBlock,
    ParsedDocument,
)

logger = logging.getLogger(__name__)

# tiktoken encoding name — GPT-4 tokenizer, closest public approximation to Claude's.
TIKTOKEN_ENCODING = "cl100k_base"


class Chunker:
    """
    Converts a ParsedDocument into a list of DocumentChunks for embedding.

    Usage:
        chunker = Chunker()
        chunks = chunker.chunk(parsed_document)
    """

    def __init__(self) -> None:
        self._enc = tiktoken.get_encoding(TIKTOKEN_ENCODING)

    def chunk(self, document: ParsedDocument) -> list[DocumentChunk]:
        """
        Main entry point. Chunks a ParsedDocument into DocumentChunks.

        Groups blocks by section_title, then applies section-aware chunking to
        each group. The global chunk index (used for chunk_id) increments across
        all sections so IDs are unique within the document.
        """
        all_chunks: list[DocumentChunk] = []

        for section_title, blocks in self._group_by_section(document.blocks):
            section_chunks = self._chunk_section(
                section_title=section_title,
                blocks=blocks,
                document=document,
                global_start=len(all_chunks),
            )
            all_chunks.extend(section_chunks)

        logger.info(
            f"Chunked '{document.document_name}': "
            f"{len(document.blocks)} blocks → {len(all_chunks)} chunks"
        )
        return all_chunks

    # ── Section grouping ──────────────────────────────────────────────────────

    def _group_by_section(
        self, blocks: list[ParsedBlock]
    ) -> list[tuple[str | None, list[ParsedBlock]]]:
        """
        Group consecutive blocks that share the same section_title.

        This is a simple run-length encoding: each time section_title changes,
        we start a new group. None section_titles are their own group (front
        matter that the parser couldn't assign to a section).

        We preserve document order throughout — no sorting or reordering.
        """
        if not blocks:
            return []

        groups: list[tuple[str | None, list[ParsedBlock]]] = []
        current_title = blocks[0].section_title
        current_group: list[ParsedBlock] = [blocks[0]]

        for block in blocks[1:]:
            if block.section_title != current_title:
                groups.append((current_title, current_group))
                current_title = block.section_title
                current_group = [block]
            else:
                current_group.append(block)

        groups.append((current_title, current_group))
        return groups

    # ── Section-level chunking ────────────────────────────────────────────────

    def _chunk_section(
        self,
        section_title: str | None,
        blocks: list[ParsedBlock],
        document: ParsedDocument,
        global_start: int,
    ) -> list[DocumentChunk]:
        """
        Produce chunks for all blocks belonging to a single section.

        Tables and images interrupt the text flow: when we hit one, we flush
        any accumulated text blocks first, then emit the table/image as its own
        chunk. Overlap state is reset after a non-text block because the semantic
        context shifts — the text after a table is usually a new topic.
        """
        chunks: list[DocumentChunk] = []
        pending_text: list[ParsedBlock] = []
        prev_text_blocks: list[ParsedBlock] = []  # end of last text run, for overlap

        for block in blocks:
            if block.block_type in ("table", "image"):
                # Flush any accumulated text before the table/image
                if pending_text:
                    text_chunks = self._split_text_run(
                        text_blocks=pending_text,
                        prev_blocks=prev_text_blocks,
                        section_title=section_title,
                        document=document,
                        start_index=global_start + len(chunks),
                    )
                    prev_text_blocks = list(pending_text)
                    pending_text = []
                    chunks.extend(text_chunks)

                # Complex tables are delegated to the vision pipeline — skip chunk
                # creation here, but still reset overlap (the table is a layout
                # boundary even when we don't emit a chunk for it).
                if block.block_type == "table" and block.is_complex_table:
                    prev_text_blocks = []
                    continue

                # Tables and images are always single chunks
                chunks.append(
                    self._make_chunk(
                        text=block.text,
                        source_blocks=[block],
                        section_title=section_title,
                        document=document,
                        index=global_start + len(chunks),
                    )
                )
                # Reset overlap: text after a table is a new context boundary
                prev_text_blocks = []

            else:
                pending_text.append(block)

        # Flush any remaining text at end of section
        if pending_text:
            text_chunks = self._split_text_run(
                text_blocks=pending_text,
                prev_blocks=prev_text_blocks,
                section_title=section_title,
                document=document,
                start_index=global_start + len(chunks),
            )
            chunks.extend(text_chunks)

        return chunks

    # ── Text splitting ────────────────────────────────────────────────────────

    def _split_text_run(
        self,
        text_blocks: list[ParsedBlock],
        prev_blocks: list[ParsedBlock],
        section_title: str | None,
        document: ParsedDocument,
        start_index: int,
    ) -> list[DocumentChunk]:
        """
        Split a sequence of text blocks from the same section into chunks.

        Strategy:
        - Work at block boundaries (each block is a paragraph — a natural unit).
        - Greedily accumulate blocks until the next block would exceed chunk_size.
        - Prepend the last N blocks from the previous run (≤ chunk_overlap tokens)
          to each new chunk for retrieval context continuity at boundaries.
        - If a single block exceeds chunk_size on its own, delegate to
          _split_oversized_block for sentence-level splitting.

        Args:
            text_blocks: Blocks to chunk (same section, all text type).
            prev_blocks: Blocks from the end of the previous text run, used to
                         compute the overlap prefix for the first new chunk.
            start_index: Global chunk index at which this run's chunks start.
        """
        chunks: list[DocumentChunk] = []
        overlap_blocks = self._select_overlap_blocks(prev_blocks)
        current_blocks: list[ParsedBlock] = []
        current_tokens = 0

        for block in text_blocks:
            if not block.text.strip():
                continue

            block_tokens = self._count_tokens(block.text)

            if block_tokens > settings.chunk_size:
                # Single oversized block: flush what we have, then split at sentences
                if current_blocks:
                    source = overlap_blocks + current_blocks
                    text = "\n\n".join(b.text for b in source)
                    chunks.append(
                        self._make_chunk(text, source, section_title, document, start_index + len(chunks))
                    )
                    overlap_blocks = self._select_overlap_blocks(current_blocks)
                    current_blocks = []
                    current_tokens = 0

                sub_chunks = self._split_oversized_block(
                    block=block,
                    section_title=section_title,
                    document=document,
                    start_index=start_index + len(chunks),
                )
                chunks.extend(sub_chunks)
                # Sentence-level chunks handle their own internal overlap;
                # reset block-level overlap so the next block starts fresh.
                overlap_blocks = []
                continue

            if current_tokens + block_tokens > settings.chunk_size and current_blocks:
                # Adding this block would overflow — flush first
                source = overlap_blocks + current_blocks
                text = "\n\n".join(b.text for b in source)
                chunks.append(
                    self._make_chunk(text, source, section_title, document, start_index + len(chunks))
                )
                overlap_blocks = self._select_overlap_blocks(current_blocks)
                current_blocks = []
                current_tokens = 0

            current_blocks.append(block)
            current_tokens += block_tokens

        # Flush any remaining blocks
        if current_blocks:
            source = overlap_blocks + current_blocks
            text = "\n\n".join(b.text for b in source)
            chunks.append(
                self._make_chunk(text, source, section_title, document, start_index + len(chunks))
            )

        return chunks

    def _split_oversized_block(
        self,
        block: ParsedBlock,
        section_title: str | None,
        document: ParsedDocument,
        start_index: int,
    ) -> list[DocumentChunk]:
        """
        Split a single text block that exceeds chunk_size at sentence boundaries.

        This is the rare case of an extremely long paragraph. All sub-chunks
        inherit the source block's page number and bbox (the highlight region
        covers the whole block regardless of which sub-chunk the answer is in).
        Overlap is carried forward as repeated trailing sentences.
        """
        sentences = self._split_into_sentences(block.text)
        if not sentences:
            return []

        chunks: list[DocumentChunk] = []
        current_sents: list[str] = []
        current_tokens = 0

        for sent in sentences:
            sent_tokens = self._count_tokens(sent)

            if current_tokens + sent_tokens > settings.chunk_size and current_sents:
                chunks.append(
                    self._make_chunk(
                        text=" ".join(current_sents),
                        source_blocks=[block],
                        section_title=section_title,
                        document=document,
                        index=start_index + len(chunks),
                    )
                )
                overlap_sents = self._select_overlap_sentences(current_sents)
                current_sents = overlap_sents + [sent]
                current_tokens = sum(self._count_tokens(s) for s in current_sents)
            else:
                current_sents.append(sent)
                current_tokens += sent_tokens

        if current_sents:
            chunks.append(
                self._make_chunk(
                    text=" ".join(current_sents),
                    source_blocks=[block],
                    section_title=section_title,
                    document=document,
                    index=start_index + len(chunks),
                )
            )

        return chunks

    # ── Overlap helpers ───────────────────────────────────────────────────────

    def _select_overlap_blocks(self, blocks: list[ParsedBlock]) -> list[ParsedBlock]:
        """
        Select the trailing blocks whose combined tokens fit within chunk_overlap.

        We walk backward through blocks and collect as many as fit. These are
        prepended to the next chunk so the context from the end of one chunk
        bleeds into the start of the next — improving retrieval at boundaries.
        """
        overlap: list[ParsedBlock] = []
        total = 0
        for block in reversed(blocks):
            t = self._count_tokens(block.text)
            if total + t > settings.chunk_overlap:
                break
            overlap.insert(0, block)
            total += t
        return overlap

    def _select_overlap_sentences(self, sentences: list[str]) -> list[str]:
        """
        Select the trailing sentences whose combined tokens fit within chunk_overlap.
        Used when splitting oversized single blocks at sentence boundaries.
        """
        overlap: list[str] = []
        total = 0
        for sent in reversed(sentences):
            t = self._count_tokens(sent)
            if total + t > settings.chunk_overlap:
                break
            overlap.insert(0, sent)
            total += t
        return overlap

    # ── Chunk construction ────────────────────────────────────────────────────

    def _make_chunk(
        self,
        text: str,
        source_blocks: list[ParsedBlock],
        section_title: str | None,
        document: ParsedDocument,
        index: int,
    ) -> DocumentChunk:
        """
        Construct a DocumentChunk from text and its contributing source blocks.

        All metadata — page numbers, bounding boxes, doc page numbers, chunk type —
        is derived from the source_blocks list. When overlap blocks are included
        in source_blocks, their pages are reflected in page_numbers too, so the
        lawyer sees the full page range that contributed text to this chunk.
        """
        page_numbers = sorted({b.page_number for b in source_blocks})

        # Collect printed page numbers, excluding unnumbered pages (front matter).
        # dict.fromkeys preserves insertion order while deduplicating.
        unique_doc_pages = list(
            dict.fromkeys(
                b.doc_page_number
                for b in source_blocks
                if b.doc_page_number is not None
            )
        )
        if unique_doc_pages:
            try:
                doc_page_numbers: list[str] | None = sorted(unique_doc_pages, key=int)
            except ValueError:
                # Non-numeric labels (e.g. Roman numerals, "A-3") — sort lexicographically
                doc_page_numbers = sorted(unique_doc_pages)
        else:
            doc_page_numbers = None

        page_bboxes = self._compute_page_bboxes(source_blocks)

        # Chunk type: TABLE if all source blocks are tables; FIGURE_DESCRIPTION if
        # any has an image; TEXT otherwise. Mixed chunks (text + table overlap) are
        # rare but treated as TEXT since the primary content is textual.
        block_types = {b.block_type for b in source_blocks}
        if block_types == {"table"}:
            chunk_type = ChunkType.TABLE
        elif any(b.has_figure for b in source_blocks):
            chunk_type = ChunkType.FIGURE_DESCRIPTION
        else:
            chunk_type = ChunkType.TEXT

        has_figure = any(b.has_figure for b in source_blocks)
        captions = [b.figure_caption for b in source_blocks if b.figure_caption]
        figure_caption = " | ".join(captions) if captions else None

        return DocumentChunk(
            text=text,
            metadata=ChunkMetadata(
                document_id=document.document_id,
                document_name=document.document_name,
                chunk_id=f"{document.document_id}_{index:04d}",
                page_numbers=page_numbers,
                doc_page_numbers=doc_page_numbers,
                section_title=section_title,
                chunk_type=chunk_type,
                token_count=self._count_tokens(text),
                page_bboxes=page_bboxes,
                has_figure=has_figure,
                figure_caption=figure_caption,
            ),
        )

    # ── Utilities ─────────────────────────────────────────────────────────────

    def _count_tokens(self, text: str) -> int:
        """Count tokens using tiktoken (GPT-4 tokenizer, close approximation to Claude's)."""
        return len(self._enc.encode(text))

    def _split_into_sentences(self, text: str) -> list[str]:
        """
        Split text at likely sentence boundaries.

        Uses a lookbehind regex that splits after terminal punctuation (. ! ?)
        followed by whitespace. This over-splits on abbreviations like "40 C.F.R."
        but for chunking that's acceptable — we just need reasonable split points,
        not linguistically perfect segmentation. Empty strings are filtered out.
        """
        raw = re.split(r"(?<=[.!?])\s+", text)
        return [s.strip() for s in raw if s.strip()]

    @staticmethod
    def _compute_page_bboxes(
        blocks: list[ParsedBlock],
    ) -> dict[str, tuple[float, float, float, float]] | None:
        """
        Compute the union bounding box per page across all source blocks.

        The union bbox is the smallest rectangle containing all blocks on a given
        page. Stored as (x0, y0, x1, y1) in PDF points — the same coordinate
        system PDF.js uses — so the frontend can highlight the passage directly.

        Returns None when no blocks have bbox data (e.g. image-only chunks where
        the parser couldn't determine a tight bounding box).
        """
        page_bbox_lists: dict[str, list[tuple[float, float, float, float]]] = {}
        for block in blocks:
            if block.bbox is None:
                continue
            key = str(block.page_number)
            page_bbox_lists.setdefault(key, []).append(block.bbox)

        if not page_bbox_lists:
            return None

        return {
            key: (
                min(b[0] for b in bbox_list),
                min(b[1] for b in bbox_list),
                max(b[2] for b in bbox_list),
                max(b[3] for b in bbox_list),
            )
            for key, bbox_list in page_bbox_lists.items()
        }
