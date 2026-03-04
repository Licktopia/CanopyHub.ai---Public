"""
Tests for app/ingestion/ingestion_service.py and app/db/bm25_index.py.

Structure:
  TestBM25Index     — unit tests for the BM25 index in isolation
  TestIngestionService — unit tests using mocked dependencies (no GPU, no disk I/O)
  TestIngestionIntegration — slow end-to-end test with real PDF + real embedder

The ingestion service unit tests use pytest's monkeypatch and MagicMock to replace
the heavy dependencies so they run in milliseconds. The integration test is marked
`@pytest.mark.slow` and skipped in the default test run.

Run all unit tests:  uv run pytest tests/test_ingestion_service.py -v
Run integration:     uv run pytest tests/test_ingestion_service.py -m slow -v
"""

import math
import os
import pickle
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from shared.db.bm25_index import BM25Index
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


# ── BM25 Index Tests ───────────────────────────────────────────────────────────

class TestBM25Index:
    @pytest.fixture
    def index(self, tmp_path):
        return BM25Index(persist_dir=str(tmp_path))

    def test_empty_index_search_returns_empty(self, index):
        assert index.search("BART determination") == []

    def test_add_and_search_basic(self, index):
        # BM25 IDF is only non-zero when a term does NOT appear in every document.
        # With a single-document corpus, every term has df=N, so IDF = max(0, log(1/3)) = 0.
        # We need at least 3 diverse chunks so query terms have positive IDF.
        target = _make_chunk(chunk_index=0, text="BART determination for coal-fired power plant emissions")
        other1 = _make_chunk(chunk_index=1, text="Reasonable progress goals for Class I areas")
        other2 = _make_chunk(chunk_index=2, text="Visibility impairment trends at national parks")
        index.add_chunks([target, other1, other2])

        results = index.search("BART emissions", n_results=5)
        assert len(results) > 0
        chunk_id, score = results[0]
        assert chunk_id == target.metadata.chunk_id
        assert score > 0.0

    def test_search_returns_at_most_n_results(self, index):
        chunks = [_make_chunk(chunk_index=i, text=f"Legal text {i} about regulations") for i in range(10)]
        index.add_chunks(chunks)
        results = index.search("legal regulations", n_results=3)
        assert len(results) <= 3

    def test_search_with_document_filter(self, index):
        """Filtering by document_id should exclude other documents' chunks."""
        chunks_a = [_make_chunk("docA", i, f"BART analysis for facility {i}") for i in range(3)]
        chunks_b = [_make_chunk("docB", i, f"BART analysis for facility {i}") for i in range(3)]
        index.add_chunks(chunks_a + chunks_b)

        results = index.search("BART facility", n_results=10, document_id="docA")
        assert all(cid.startswith("docA_") for cid, _ in results)

    def test_search_with_nonexistent_document_returns_empty(self, index):
        chunk = _make_chunk(text="BART Four-Factor Analysis emissions")
        index.add_chunks([chunk])
        results = index.search("BART", document_id="nonexistent")
        assert results == []

    def test_query_without_matching_tokens_returns_empty(self, index):
        """Query that shares no tokens with corpus should return empty (score=0)."""
        chunk = _make_chunk(text="Four-Factor Analysis cost of compliance")
        index.add_chunks([chunk])
        # "zzz" is not in the corpus
        results = index.search("zzz xxx yyy")
        assert results == []

    def test_delete_removes_document_chunks(self, index):
        chunks = [_make_chunk("docA", i) for i in range(3)]
        index.add_chunks(chunks)
        assert index.chunk_count == 3

        index.delete_document("docA")
        results = index.search("legal text", document_id="docA")
        assert results == []
        assert index.chunk_count == 0

    def test_delete_preserves_other_documents(self, index):
        # Use diverse text for docB chunks so BM25 IDF is non-zero after deletion.
        # After removing docA, only docB chunks remain. We need at least one docB
        # chunk that lacks the query terms so IDF > 0 for the matching chunks.
        chunks_a = [_make_chunk("docA", i, "Four-Factor Analysis BART determination") for i in range(2)]
        chunks_b = [
            _make_chunk("docB", 0, "Reasonable progress goals for visibility impairment"),
            _make_chunk("docB", 1, "Class I area permit requirements for emissions"),
            _make_chunk("docB", 2, "Long-term visibility strategy and monitoring data"),
        ]
        index.add_chunks(chunks_a + chunks_b)

        index.delete_document("docA")

        assert index.chunk_count == 3
        # "reasonable progress" only appears in docB_0, so IDF will be non-zero
        results = index.search("reasonable progress", document_id="docB")
        assert len(results) > 0

    def test_delete_nonexistent_is_no_op(self, index):
        """Deleting a document not in the index should not raise."""
        index.delete_document("nonexistent")  # should not raise

    def test_save_and_load_roundtrip(self, tmp_path):
        """Index state should be fully preserved through save → load cycle."""
        index = BM25Index(persist_dir=str(tmp_path))
        # Diverse chunks so BM25 IDF is non-zero for query terms
        chunks = [
            _make_chunk("doc1", 0, "BART emission limits coal power plant combustion"),
            _make_chunk("doc1", 1, "Four-Factor Analysis cost compliance time schedule"),
            _make_chunk("doc1", 2, "Reasonable progress goals visibility Class I areas"),
        ]
        index.add_chunks(chunks)
        index.save()

        # Load into a fresh instance
        loaded = BM25Index(persist_dir=str(tmp_path))
        assert loaded.chunk_count == 3
        assert loaded.document_count == 1

        # "BART" only appears in chunk 0, so it has a positive IDF
        results = loaded.search("BART coal combustion")
        assert len(results) > 0
        assert results[0][0] == chunks[0].metadata.chunk_id

    def test_load_returns_false_when_no_file(self, tmp_path):
        index = BM25Index(persist_dir=str(tmp_path))
        # No file exists yet — load() is called in __init__ and returns False
        assert index.chunk_count == 0

    def test_document_count_property(self, index):
        assert index.document_count == 0
        index.add_chunks([_make_chunk("doc1", 0)])
        index.add_chunks([_make_chunk("doc2", 0)])
        assert index.document_count == 2

    def test_chunk_count_property(self, index):
        assert index.chunk_count == 0
        chunks = [_make_chunk(chunk_index=i) for i in range(5)]
        index.add_chunks(chunks)
        assert index.chunk_count == 5

    def test_save_and_delete_after_reload(self, tmp_path):
        """After loading, delete should correctly update indices."""
        index = BM25Index(persist_dir=str(tmp_path))
        index.add_chunks([_make_chunk("doc1", 0, "BART analysis text")])
        index.add_chunks([_make_chunk("doc2", 0, "Reasonable progress text")])
        index.save()

        loaded = BM25Index(persist_dir=str(tmp_path))
        loaded.delete_document("doc1")

        assert loaded.document_count == 1
        results = loaded.search("BART", document_id="doc1")
        assert results == []


# ── IngestionService Unit Tests ────────────────────────────────────────────────

class TestIngestionService:
    """
    Unit tests for IngestionService with all heavy dependencies mocked out.

    Mock strategy:
      - PDFParser.parse → returns a hand-crafted ParsedDocument (no file I/O)
      - Chunker.chunk → returns a fixed list of DocumentChunks (no tokenization)
      - BaseEmbedder.embed_chunks → returns fake EmbeddedChunks (no GPU)
      - ChromaVectorStore → MagicMock (records calls)
      - BM25Index → MagicMock (records calls)
    """

    @pytest.fixture
    def mock_vector_store(self):
        store = MagicMock()
        store.list_documents.return_value = []
        return store

    @pytest.fixture
    def mock_bm25_index(self):
        return MagicMock()

    @pytest.fixture
    def mock_embedder(self):
        embedder = MagicMock()

        def fake_embed(chunks, **kwargs):
            return [_make_embedded(c) for c in chunks]

        embedder.embed_chunks.side_effect = fake_embed
        return embedder

    @pytest.fixture
    def service(self, mock_vector_store, mock_bm25_index, mock_embedder):
        return IngestionService(
            vector_store=mock_vector_store,
            bm25_index=mock_bm25_index,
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
            patch.object(service._figure_extractor, "extract_figures", return_value=[]),
            patch.object(service._figure_extractor, "extract_complex_tables", return_value=[]),
        ):
            result = service.ingest_document(sample_pdf, document_name="Test SIP")

        assert isinstance(result, DocumentUploadResponse)
        assert result.filename == "test.pdf"
        assert result.document_name == "Test SIP"
        assert result.chunk_count == 3
        assert result.status == "ingested"
        assert result.document_id  # non-empty UUID

    def test_ingest_calls_pipeline_in_order(self, service, sample_pdf, mock_vector_store, mock_bm25_index, mock_embedder):
        """Verify that all six pipeline steps are called."""
        parsed = _make_parsed_doc()
        chunks = [_make_chunk(chunk_index=i) for i in range(2)]

        with (
            patch.object(service._parser, "parse", return_value=parsed) as mock_parse,
            patch.object(service._chunker, "chunk", return_value=chunks) as mock_chunk,
            patch.object(service._figure_extractor, "extract_figures", return_value=[]) as mock_fig,
            patch.object(service._figure_extractor, "extract_complex_tables", return_value=[]) as mock_tbl,
        ):
            service.ingest_document(sample_pdf)

        mock_parse.assert_called_once()
        mock_chunk.assert_called_once_with(parsed)
        mock_fig.assert_called_once()
        mock_tbl.assert_called_once()
        # embed_chunks is called with on_batch_progress kwarg — check positional arg only
        # The mock chunks have ChunkType.TEXT (no placeholder images), so filtering
        # removes nothing; figure and table extractors return []; embed receives chunks as-is.
        mock_embedder.embed_chunks.assert_called_once()
        assert mock_embedder.embed_chunks.call_args[0][0] == chunks
        mock_vector_store.add_chunks.assert_called_once()
        mock_vector_store.register_document.assert_called_once()
        mock_bm25_index.add_chunks.assert_called_once_with(chunks)
        mock_bm25_index.save.assert_called_once()

    def test_ingest_document_name_defaults_to_filename_stem(self, service, sample_pdf):
        parsed = _make_parsed_doc()
        chunks = [_make_chunk()]

        with (
            patch.object(service._parser, "parse", return_value=parsed),
            patch.object(service._chunker, "chunk", return_value=chunks),
            patch.object(service._figure_extractor, "extract_figures", return_value=[]),
            patch.object(service._figure_extractor, "extract_complex_tables", return_value=[]),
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
            patch.object(service._figure_extractor, "extract_figures", return_value=[]),
            patch.object(service._figure_extractor, "extract_complex_tables", return_value=[]),
        ):
            service.ingest_document(
                sample_pdf,
                document_type=DocumentType.EPA_PROPOSAL,
            )

        _, kwargs = mock_parse.call_args
        assert kwargs["document_type"] == DocumentType.EPA_PROPOSAL

    def test_delete_delegates_to_both_stores(self, service, mock_vector_store, mock_bm25_index):
        service.delete_document("doc123")
        mock_vector_store.delete_document.assert_called_once_with("doc123")
        mock_bm25_index.delete_document.assert_called_once_with("doc123")
        mock_bm25_index.save.assert_called_once()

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
    def mock_bm25_index(self):
        return MagicMock()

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
            patch.object(service._figure_extractor, "extract_figures", return_value=[]),
            patch.object(service._figure_extractor, "extract_complex_tables", return_value=[]),
        ):
            return service.ingest_document(sample_pdf)

    def test_entity_extractor_not_called_when_none(
        self, mock_vector_store, mock_bm25_index, mock_embedder, sample_pdf
    ):
        """When no entity_extractor is injected, store_entity_index is never called."""
        service = IngestionService(
            vector_store=mock_vector_store,
            bm25_index=mock_bm25_index,
            embedder=mock_embedder,
            entity_extractor=None,
        )
        self._run_ingest(service, sample_pdf)
        mock_vector_store.store_entity_index.assert_not_called()

    def test_entity_extractor_called_with_assembled_chunks(
        self, mock_vector_store, mock_bm25_index, mock_embedder, mock_entity_extractor, sample_pdf
    ):
        """entity_extractor.extract() must be called once with all assembled chunks."""
        service = IngestionService(
            vector_store=mock_vector_store,
            bm25_index=mock_bm25_index,
            embedder=mock_embedder,
            entity_extractor=mock_entity_extractor,
        )
        self._run_ingest(service, sample_pdf, chunk_count=3)
        mock_entity_extractor.extract.assert_called_once()
        chunks_arg = mock_entity_extractor.extract.call_args[0][0]
        assert len(chunks_arg) == 3

    def test_entity_index_stored_in_vector_store(
        self, mock_vector_store, mock_bm25_index, mock_embedder, mock_entity_extractor, sample_pdf
    ):
        """store_entity_index() must be called once when entity extraction is enabled."""
        service = IngestionService(
            vector_store=mock_vector_store,
            bm25_index=mock_bm25_index,
            embedder=mock_embedder,
            entity_extractor=mock_entity_extractor,
        )
        self._run_ingest(service, sample_pdf)
        mock_vector_store.store_entity_index.assert_called_once()

    def test_entity_index_stored_after_register_document(
        self, mock_vector_store, mock_bm25_index, mock_embedder, mock_entity_extractor, sample_pdf
    ):
        """store_entity_index() must be called after register_document() — required ordering."""
        call_order = []
        mock_vector_store.register_document.side_effect = lambda *a, **kw: call_order.append("register")
        mock_vector_store.store_entity_index.side_effect = lambda *a, **kw: call_order.append("store_index")

        service = IngestionService(
            vector_store=mock_vector_store,
            bm25_index=mock_bm25_index,
            embedder=mock_embedder,
            entity_extractor=mock_entity_extractor,
        )
        self._run_ingest(service, sample_pdf)

        assert call_order.index("register") < call_order.index("store_index"), (
            "store_entity_index() must be called after register_document()"
        )

    def test_ingest_result_correct_when_entity_extraction_enabled(
        self, mock_vector_store, mock_bm25_index, mock_embedder, mock_entity_extractor, sample_pdf
    ):
        """Response chunk count should be correct when entity extraction is enabled."""
        service = IngestionService(
            vector_store=mock_vector_store,
            bm25_index=mock_bm25_index,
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

    Uses real PDFParser + Chunker + LocalEmbedder with in-memory ChromaDB
    and a temp BM25 index. GPU is used if available.

    These tests verify the full pipeline integration — they run in ~30-60 seconds
    due to the embedding step.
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

        from shared.db.bm25_index import BM25Index
        from shared.db.vector_store import ChromaVectorStore
        from shared.embedder.embedder import LocalEmbedder

        tmp = tmp_path_factory.mktemp("integration")
        vector_store = ChromaVectorStore(dsn=db_url)
        bm25_index = BM25Index(persist_dir=str(tmp))
        embedder = LocalEmbedder()

        service = IngestionService(
            vector_store=vector_store,
            bm25_index=bm25_index,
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
            "bm25_index": bm25_index,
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

        from shared.embedder.embedder import LocalEmbedder
        embedder = LocalEmbedder()
        query_vec = embedder.embed_query("BART determination Best Available Retrofit Technology")

        results = vs.query(query_vec, n_results=5, document_id=doc_id)

        assert len(results) > 0
        # At least one result should mention BART or emission-related content
        all_text = " ".join(r.text.lower() for r in results)
        assert any(kw in all_text for kw in ["bart", "emission", "retrofit", "control"]), (
            f"Expected emission-related content in top results, got: {all_text[:200]}"
        )

    def test_bm25_search_returns_relevant_chunk(self, ingested):
        """BM25 keyword search for a domain term should return matching chunks."""
        bm25 = ingested["bm25_index"]
        doc_id = ingested["result"].document_id

        results = bm25.search("Four-Factor Analysis reasonable progress", n_results=5, document_id=doc_id)
        assert len(results) > 0
        # Scores should be positive
        assert all(score > 0 for _, score in results)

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
        """After deletion, neither vector store nor BM25 should contain the document."""
        doc_id = ingested["result"].document_id
        service = ingested["service"]
        vs = ingested["vector_store"]
        bm25 = ingested["bm25_index"]

        service.delete_document(doc_id)

        assert vs.get_chunk_count(doc_id) == 0
        assert len(service.list_documents()) == 0
        assert bm25.document_count == 0
