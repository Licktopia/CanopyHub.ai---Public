"""
Tests for ingestion/ingestion_service.py.

Structure:
  TestIngestionService          — unit tests using mocked dependencies (no GPU, no disk I/O)
  TestIngestionServiceEntityExtraction — entity extraction step unit tests
  TestIngestionIntegration      — slow end-to-end test with real PDF + real embedder

The ingestion service unit tests use pytest's monkeypatch and MagicMock to replace
the heavy dependencies so they run in milliseconds. The integration test is marked
`@pytest.mark.slow` and skipped in the default test run.

Run all unit tests:  uv run pytest tests/test_ingestion_service.py -v
Run integration:     uv run pytest tests/test_ingestion_service.py -m slow -v
"""

import math
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from ingestion.ingestion_service import IngestionService
from shared.models.schemas import (
    ChunkMetadata,
    ChunkType,
    DocumentChunk,
    DocumentEntityIndex,
    DocumentRecord,
    DocumentType,
    DocumentUploadResponse,
    EmbeddedChunk,
    ParsedBlock,
    ParsedDocument,
)


# ── Helpers ────────────────────────────────────────────────────────────────────

EMBED_DIM = 1024  # must match vector(1024) column


def _unit_vec(*components: float) -> list[float]:
    """Return a unit-length 1024-dim vector. First N dims carry the given values; rest are zero."""
    padded = list(components) + [0.0] * (EMBED_DIM - len(components))
    mag = math.sqrt(sum(c * c for c in padded))
    return [c / mag for c in padded]


def _make_chunk(
    document_id: str = "doc1",
    chunk_index: int = 0,
    text: str = "Sample legal text about BART",
) -> DocumentChunk:
    meta = ChunkMetadata(
        document_id=document_id,
        document_name="Test Document",
        chunk_id=f"{document_id}_{chunk_index:04d}",
        page_numbers=[chunk_index + 1],
        doc_page_numbers=[str(chunk_index + 1)],
        section_title="Test Section",
        token_count=len(text.split()),
    )
    return DocumentChunk(text=text, metadata=meta)


def _make_embedded(chunk: DocumentChunk) -> EmbeddedChunk:
    return EmbeddedChunk(chunk=chunk, embedding=_unit_vec(1, 0, 0, 0))


def _make_parsed_doc(document_id: str = "doc1", block_count: int = 3) -> ParsedDocument:
    blocks = [
        ParsedBlock(
            text=f"Block {i} with some legal content about emissions and visibility.",
            page_number=i + 1,
            block_type="text",
            section_title="Test Section",
            doc_page_number=str(i + 1),
        )
        for i in range(block_count)
    ]
    return ParsedDocument(
        document_id=document_id,
        filename="test.pdf",
        document_name="Test Document",
        page_count=block_count,
        document_type=DocumentType.REGIONAL_HAZE_SIP,
        blocks=blocks,
    )


# ── IngestionService Unit Tests ────────────────────────────────────────────────

class TestIngestionService:
    """
    Unit tests for IngestionService with all heavy dependencies mocked out.

    Mock strategy:
      - PDFParser.parse → returns a hand-crafted ParsedDocument (no file I/O)
      - Chunker.chunk → returns a fixed list of DocumentChunks (no tokenization)
      - BaseEmbedder.embed_chunks → returns fake EmbeddedChunks (no GPU)
      - PGVectorStore → MagicMock (records calls)
    """

    @pytest.fixture
    def mock_vector_store(self):
        store = MagicMock()
        store.list_documents.return_value = []
        return store

    @pytest.fixture
    def mock_embedder(self):
        embedder = MagicMock()

        def fake_embed(chunks, **kwargs):
            return [_make_embedded(c) for c in chunks]

        embedder.embed_chunks.side_effect = fake_embed
        return embedder

    @pytest.fixture
    def service(self, mock_vector_store, mock_embedder):
        return IngestionService(
            vector_store=mock_vector_store,
            embedder=mock_embedder,
        )

    @pytest.fixture
    def sample_pdf(self, tmp_path):
        """Create a minimal placeholder file (not a real PDF) just to satisfy file_path.exists()."""
        pdf = tmp_path / "test.pdf"
        pdf.write_bytes(b"%PDF-1.4 placeholder")
        return pdf

    def test_ingest_returns_upload_response(self, service, sample_pdf):
        parsed = _make_parsed_doc()
        chunks = [_make_chunk(chunk_index=i) for i in range(3)]

        with (
            patch.object(service._parser, "parse", return_value=parsed),
            patch.object(service._chunker, "chunk", return_value=chunks),
            patch.object(service._figure_extractor, "extract_figures", return_value=([], 0)),
            patch.object(service._figure_extractor, "extract_complex_tables", return_value=([], 0)),
        ):
            result = service.ingest_document(sample_pdf, document_name="Test SIP")

        assert isinstance(result, DocumentUploadResponse)
        assert result.filename == "test.pdf"
        assert result.document_name == "Test SIP"
        assert result.chunk_count == 3
        assert result.status == "ingested"
        assert result.document_id  # non-empty UUID

    def test_ingest_calls_pipeline_in_order(self, service, sample_pdf, mock_vector_store, mock_embedder):
        """Verify that all pipeline steps are called in order."""
        parsed = _make_parsed_doc()
        chunks = [_make_chunk(chunk_index=i) for i in range(2)]

        with (
            patch.object(service._parser, "parse", return_value=parsed) as mock_parse,
            patch.object(service._chunker, "chunk", return_value=chunks) as mock_chunk,
            patch.object(service._figure_extractor, "extract_figures", return_value=([], 0)) as mock_fig,
            patch.object(service._figure_extractor, "extract_complex_tables", return_value=([], 0)) as mock_tbl,
        ):
            service.ingest_document(sample_pdf)

        mock_parse.assert_called_once()
        mock_chunk.assert_called_once_with(parsed)
        mock_fig.assert_called_once()
        mock_tbl.assert_called_once()
        mock_embedder.embed_chunks.assert_called_once()
        assert mock_embedder.embed_chunks.call_args[0][0] == chunks
        mock_vector_store.add_chunks.assert_called_once()
        mock_vector_store.register_document.assert_called_once()

    def test_ingest_document_name_defaults_to_filename_stem(self, service, sample_pdf):
        parsed = _make_parsed_doc()
        chunks = [_make_chunk()]

        with (
            patch.object(service._parser, "parse", return_value=parsed),
            patch.object(service._chunker, "chunk", return_value=chunks),
            patch.object(service._figure_extractor, "extract_figures", return_value=([], 0)),
            patch.object(service._figure_extractor, "extract_complex_tables", return_value=([], 0)),
        ):
            result = service.ingest_document(sample_pdf)  # no document_name

        assert result.document_name == "test"  # stem of "test.pdf"

    def test_ingest_raises_file_not_found(self, service, tmp_path):
        with pytest.raises(FileNotFoundError, match="test.pdf"):
            service.ingest_document(tmp_path / "test.pdf")

    def test_ingest_passes_document_type_to_parser(self, service, sample_pdf):
        parsed = _make_parsed_doc()
        chunks = [_make_chunk()]

        with (
            patch.object(service._parser, "parse", return_value=parsed) as mock_parse,
            patch.object(service._chunker, "chunk", return_value=chunks),
            patch.object(service._figure_extractor, "extract_figures", return_value=([], 0)),
            patch.object(service._figure_extractor, "extract_complex_tables", return_value=([], 0)),
        ):
            service.ingest_document(
                sample_pdf,
                document_type=DocumentType.EPA_PROPOSAL,
            )

        _, kwargs = mock_parse.call_args
        assert kwargs["document_type"] == DocumentType.EPA_PROPOSAL

    def test_quality_signals_passed_to_register_document(
        self, service, sample_pdf, mock_vector_store
    ):
        """register_document() must receive computed quality signal columns."""
        parsed = _make_parsed_doc()
        # Two chunks with known text lengths and section_titles for predictable metrics.
        chunks = [_make_chunk(chunk_index=i, text="A" * 100) for i in range(2)]

        with (
            patch.object(service._parser, "parse", return_value=parsed),
            patch.object(service._chunker, "chunk", return_value=chunks),
            patch.object(service._figure_extractor, "extract_figures", return_value=([], 0)),
            patch.object(service._figure_extractor, "extract_complex_tables", return_value=([], 0)),
        ):
            service.ingest_document(sample_pdf)

        _, kwargs = mock_vector_store.register_document.call_args
        assert kwargs["avg_chars_per_chunk"] == 100
        assert kwargs["section_title_coverage"] == 1.0  # all chunks have section_title="Test Section"
        assert kwargs["vision_chunk_count"] == 0
        assert kwargs["figure_extraction_error_count"] == 0
        assert kwargs["entity_count"] is None  # no entity extractor
        # has_toc and table_count come from ParsedDocument defaults
        assert kwargs["has_toc"] is False
        assert kwargs["table_count"] == 0

    def test_delete_delegates_to_vector_store(self, service, mock_vector_store):
        service.delete_document("doc123")
        mock_vector_store.delete_document.assert_called_once_with("doc123")

    def test_list_documents_delegates_to_vector_store(self, service, mock_vector_store):
        expected = [
            DocumentRecord(
                document_id="d1",
                filename="sip.pdf",
                document_type=DocumentType.REGIONAL_HAZE_SIP,
                page_count=100,
                chunk_count=250,
            )
        ]
        mock_vector_store.list_documents.return_value = expected
        result = service.list_documents()
        assert result == expected
        mock_vector_store.list_documents.assert_called_once()


# ── Entity Extraction Integration in Ingestion Service ─────────────────────────

class TestIngestionServiceEntityExtraction:
    """
    Tests for the entity extraction step in IngestionService.

    Uses the same mock strategy as TestIngestionService — all heavy dependencies
    are replaced with MagicMocks. The EntityExtractor is also mocked so no LLM
    API calls are made.
    """

    @pytest.fixture
    def mock_vector_store(self):
        store = MagicMock()
        store.list_documents.return_value = []
        return store

    @pytest.fixture
    def mock_embedder(self):
        embedder = MagicMock()
        embedder.embed_chunks.side_effect = lambda chunks, **kw: [_make_embedded(c) for c in chunks]
        return embedder

    @pytest.fixture
    def mock_entity_extractor(self):
        """Entity extractor that returns all chunks unchanged + an empty entity index."""
        from datetime import datetime, timezone
        extractor = MagicMock()

        def fake_extract(chunks, on_progress=None):
            index = DocumentEntityIndex(
                document_id=chunks[0].metadata.document_id if chunks else "",
                entities=[],
                extracted_at=datetime.now(timezone.utc).isoformat(),
            )
            return chunks, index

        extractor.extract.side_effect = fake_extract
        return extractor

    @pytest.fixture
    def sample_pdf(self, tmp_path):
        pdf = tmp_path / "test.pdf"
        pdf.write_bytes(b"%PDF-1.4 placeholder")
        return pdf

    def _run_ingest(self, service, sample_pdf, chunk_count: int = 3):
        parsed = _make_parsed_doc()
        chunks = [_make_chunk(chunk_index=i) for i in range(chunk_count)]
        with (
            patch.object(service._parser, "parse", return_value=parsed),
            patch.object(service._chunker, "chunk", return_value=chunks),
            patch.object(service._figure_extractor, "extract_figures", return_value=([], 0)),
            patch.object(service._figure_extractor, "extract_complex_tables", return_value=([], 0)),
        ):
            return service.ingest_document(sample_pdf)

    def test_entity_extractor_not_called_when_none(
        self, mock_vector_store, mock_embedder, sample_pdf
    ):
        """When no entity_extractor is injected, store_entity_index is never called."""
        service = IngestionService(
            vector_store=mock_vector_store,
            embedder=mock_embedder,
            entity_extractor=None,
        )
        self._run_ingest(service, sample_pdf)
        mock_vector_store.store_entity_index.assert_not_called()

    def test_entity_extractor_called_with_assembled_chunks(
        self, mock_vector_store, mock_embedder, mock_entity_extractor, sample_pdf
    ):
        """entity_extractor.extract() must be called once with all assembled chunks."""
        service = IngestionService(
            vector_store=mock_vector_store,
            embedder=mock_embedder,
            entity_extractor=mock_entity_extractor,
        )
        self._run_ingest(service, sample_pdf, chunk_count=3)
        mock_entity_extractor.extract.assert_called_once()
        chunks_arg = mock_entity_extractor.extract.call_args[0][0]
        assert len(chunks_arg) == 3

    def test_entity_index_stored_in_vector_store(
        self, mock_vector_store, mock_embedder, mock_entity_extractor, sample_pdf
    ):
        """store_entity_index() must be called once when entity extraction is enabled."""
        service = IngestionService(
            vector_store=mock_vector_store,
            embedder=mock_embedder,
            entity_extractor=mock_entity_extractor,
        )
        self._run_ingest(service, sample_pdf)
        mock_vector_store.store_entity_index.assert_called_once()

    def test_entity_index_stored_after_register_document(
        self, mock_vector_store, mock_embedder, mock_entity_extractor, sample_pdf
    ):
        """store_entity_index() must be called after register_document() — required ordering."""
        call_order = []
        mock_vector_store.register_document.side_effect = lambda *a, **kw: call_order.append("register")
        mock_vector_store.store_entity_index.side_effect = lambda *a, **kw: call_order.append("store_index")

        service = IngestionService(
            vector_store=mock_vector_store,
            embedder=mock_embedder,
            entity_extractor=mock_entity_extractor,
        )
        self._run_ingest(service, sample_pdf)

        assert call_order.index("register") < call_order.index("store_index"), (
            "store_entity_index() must be called after register_document()"
        )

    def test_ingest_result_correct_when_entity_extraction_enabled(
        self, mock_vector_store, mock_embedder, mock_entity_extractor, sample_pdf
    ):
        """Response chunk count should be correct when entity extraction is enabled."""
        service = IngestionService(
            vector_store=mock_vector_store,
            embedder=mock_embedder,
            entity_extractor=mock_entity_extractor,
        )
        result = self._run_ingest(service, sample_pdf, chunk_count=5)
        assert result.chunk_count == 5
        assert result.status == "ingested"


# ── Integration Test ───────────────────────────────────────────────────────────

HAWAII_SIP = Path("tests/test_documents/Hawaii-2024-SIP-Revision.pdf")


@pytest.mark.slow
class TestIngestionIntegration:
    """
    End-to-end test: ingest a real SIP PDF and verify the results.

    Uses real PDFParser + Chunker + VoyageEmbedder with PostgreSQL.
    FTS search is tested via PGVectorStore.fts_search() — no separate index needed.

    These tests run in ~30-60 seconds due to the embedding step.
    """

    @pytest.fixture(scope="class")
    def ingested(self, tmp_path_factory):
        """
        Ingest the Hawaii SIP once for all tests in this class.
        scope="class" avoids re-ingesting for each test method.
        """
        if not HAWAII_SIP.exists():
            pytest.skip(f"Test PDF not found: {HAWAII_SIP}")

        db_url = os.environ.get("DATABASE_TEST_URL")
        if not db_url:
            pytest.skip("DATABASE_TEST_URL not set — skipping integration test")

        from shared.db.vector_store import PGVectorStore
        from shared.embedder.embedder import VoyageEmbedder

        vector_store = PGVectorStore(dsn=db_url)
        embedder = VoyageEmbedder()

        service = IngestionService(
            vector_store=vector_store,
            embedder=embedder,
        )

        result = service.ingest_document(
            HAWAII_SIP,
            document_name="Hawaii 2024 SIP Revision",
            document_type=DocumentType.REGIONAL_HAZE_SIP,
        )

        return {
            "result": result,
            "service": service,
            "vector_store": vector_store,
        }

    def test_ingestion_returns_valid_response(self, ingested):
        result = ingested["result"]
        assert isinstance(result, DocumentUploadResponse)
        assert result.status == "ingested"
        assert result.filename == "Hawaii-2024-SIP-Revision.pdf"
        assert result.document_name == "Hawaii 2024 SIP Revision"
        assert result.page_count > 0
        assert result.chunk_count > 0
        assert result.document_id  # non-empty

    def test_chunks_are_stored_in_vector_store(self, ingested):
        result = ingested["result"]
        stored_count = ingested["vector_store"].get_chunk_count(result.document_id)
        assert stored_count == result.chunk_count

    def test_document_appears_in_registry(self, ingested):
        result = ingested["result"]
        docs = ingested["service"].list_documents()
        assert len(docs) == 1
        doc = docs[0]
        assert doc.document_id == result.document_id
        assert doc.chunk_count == result.chunk_count

    def test_vector_search_returns_relevant_chunk(self, ingested):
        """A query about BART should retrieve chunks mentioning BART."""
        vs = ingested["vector_store"]
        doc_id = ingested["result"].document_id

        from shared.embedder.embedder import VoyageEmbedder
        embedder = VoyageEmbedder()
        query_vec = embedder.embed_query("BART determination Best Available Retrofit Technology")

        results = vs.query(query_vec, n_results=5, document_id=doc_id)

        assert len(results) > 0
        all_text = " ".join(r.text.lower() for r in results)
        assert any(kw in all_text for kw in ["bart", "emission", "retrofit", "control"]), (
            f"Expected emission-related content in top results, got: {all_text[:200]}"
        )

    def test_fts_search_returns_relevant_chunk(self, ingested):
        """FTS keyword search for a domain term should return matching chunks."""
        vs = ingested["vector_store"]
        doc_id = ingested["result"].document_id

        results = vs.fts_search("Four-Factor Analysis reasonable progress", n_results=5, document_id=doc_id)
        assert len(results) > 0
        all_text = " ".join(r.text.lower() for r in results)
        assert "four" in all_text or "factor" in all_text or "progress" in all_text

    def test_all_chunks_have_page_numbers(self, ingested):
        """Every stored chunk must have at least one page number (citation requirement)."""
        vs = ingested["vector_store"]
        doc_id = ingested["result"].document_id
        chunks = vs.get_document_chunks(doc_id)

        for chunk in chunks:
            assert chunk.metadata.page_numbers, (
                f"Chunk {chunk.metadata.chunk_id!r} has empty page_numbers"
            )

    def test_delete_removes_all_data(self, ingested):
        """After deletion, the vector store and FTS index should contain no chunks."""
        doc_id = ingested["result"].document_id
        service = ingested["service"]
        vs = ingested["vector_store"]

        service.delete_document(doc_id)

        assert vs.get_chunk_count(doc_id) == 0
        assert len(service.list_documents()) == 0
        # FTS results should also be empty since the chunks were deleted
        fts_results = vs.fts_search("Four-Factor Analysis", n_results=5, document_id=doc_id)
        assert fts_results == []
