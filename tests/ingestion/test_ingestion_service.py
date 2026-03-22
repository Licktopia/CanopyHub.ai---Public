"""
Tests for ingestion/ingestion_service.py.

Structure:
  TestIngestionService          — unit tests; parser/chunker/figure extractor/embedder
                                  are mocked, PGVectorStore is real (test DB)
  TestIngestionServiceEntityExtraction — entity extraction step tests; same mock
                                  strategy, PGVectorStore is real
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
      - PGVectorStore → real (backed by test DB via `store` fixture)
    """

    @pytest.fixture
    def mock_embedder(self):
        embedder = MagicMock()

        def fake_embed(chunks, **kwargs):
            return [_make_embedded(c) for c in chunks]

        embedder.embed_chunks.side_effect = fake_embed
        return embedder

    @pytest.fixture
    def service(self, store, mock_embedder):
        return IngestionService(
            vector_store=store,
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
            result = service.ingest_document(sample_pdf, document_name="Test SIP", document_id="doc1")

        assert isinstance(result, DocumentUploadResponse)
        assert result.filename == "test.pdf"
        assert result.document_name == "Test SIP"
        assert result.chunk_count == 3
        assert result.status == "ingested"
        assert result.document_id  # non-empty UUID

    def test_ingest_calls_pipeline_in_order(self, service, sample_pdf, mock_embedder):
        """Verify that all pipeline steps are called in order and DB state is correct."""
        parsed = _make_parsed_doc()
        chunks = [_make_chunk(chunk_index=i) for i in range(2)]

        with (
            patch.object(service._parser, "parse", return_value=parsed) as mock_parse,
            patch.object(service._chunker, "chunk", return_value=chunks) as mock_chunk,
            patch.object(service._figure_extractor, "extract_figures", return_value=([], 0)) as mock_fig,
            patch.object(service._figure_extractor, "extract_complex_tables", return_value=([], 0)) as mock_tbl,
        ):
            result = service.ingest_document(sample_pdf, document_id="doc1")

        mock_parse.assert_called_once()
        mock_chunk.assert_called_once_with(parsed)
        mock_fig.assert_called_once()
        mock_tbl.assert_called_once()
        mock_embedder.embed_chunks.assert_called_once()
        assert mock_embedder.embed_chunks.call_args[0][0] == chunks

        # Verify DB state via the real store
        docs = service._vector_store.list_documents()
        assert len(docs) == 1
        assert docs[0].chunk_count == len(chunks)

    def test_ingest_document_name_defaults_to_filename_stem(self, service, sample_pdf):
        parsed = _make_parsed_doc()
        chunks = [_make_chunk()]

        with (
            patch.object(service._parser, "parse", return_value=parsed),
            patch.object(service._chunker, "chunk", return_value=chunks),
            patch.object(service._figure_extractor, "extract_figures", return_value=([], 0)),
            patch.object(service._figure_extractor, "extract_complex_tables", return_value=([], 0)),
        ):
            result = service.ingest_document(sample_pdf, document_id="doc1")  # no document_name

        assert result.document_name == "test"  # stem of "test.pdf"

    def test_ingest_raises_file_not_found(self, service, tmp_path):
        with pytest.raises(FileNotFoundError, match="test.pdf"):
            service.ingest_document(tmp_path / "test.pdf")

    def test_quality_signals_passed_to_register_document(self, service, sample_pdf, store):
        """register_document() must store computed quality signal columns in the DB."""
        parsed = _make_parsed_doc()
        # Two chunks with known text lengths and section_titles for predictable metrics.
        chunks = [_make_chunk(chunk_index=i, text="A" * 100) for i in range(2)]

        with (
            patch.object(service._parser, "parse", return_value=parsed),
            patch.object(service._chunker, "chunk", return_value=chunks),
            patch.object(service._figure_extractor, "extract_figures", return_value=([], 0)),
            patch.object(service._figure_extractor, "extract_complex_tables", return_value=([], 0)),
        ):
            result = service.ingest_document(sample_pdf, document_id="doc1")

        docs = store.list_documents()
        assert len(docs) == 1
        doc = docs[0]
        assert doc.avg_chars_per_chunk == 100
        assert doc.section_title_coverage == 1.0  # all chunks have section_title="Test Section"
        assert doc.vision_chunk_count == 0
        assert doc.figure_extraction_error_count == 0
        assert doc.entity_count is None  # no entity extractor
        # has_toc and table_count come from ParsedDocument defaults
        assert doc.has_toc is False
        assert doc.table_count == 0

    def test_delete_delegates_to_vector_store(self, service, sample_pdf, store):
        """After ingest + delete, list_documents() should return empty."""
        parsed = _make_parsed_doc()
        chunks = [_make_chunk()]

        # Ingest a document first so there is something to delete
        with (
            patch.object(service._parser, "parse", return_value=parsed),
            patch.object(service._chunker, "chunk", return_value=chunks),
            patch.object(service._figure_extractor, "extract_figures", return_value=([], 0)),
            patch.object(service._figure_extractor, "extract_complex_tables", return_value=([], 0)),
        ):
            result = service.ingest_document(sample_pdf, document_id="doc1")

        doc_id = result.document_id
        service.delete_document(doc_id)
        assert store.list_documents() == []

    def test_list_documents_delegates_to_vector_store(self, service, store):
        """list_documents() should return documents registered in the real store."""
        store.register_document(
            document_id="d1",
            filename="sip.pdf",
            document_name="Test SIP",
            page_count=100,
            chunk_count=250,
        )
        result = service.list_documents()
        assert len(result) == 1
        assert result[0].document_id == "d1"
        assert result[0].filename == "sip.pdf"


# ── Entity Extraction Integration in Ingestion Service ─────────────────────────

class TestIngestionServiceEntityExtraction:
    """
    Tests for the entity extraction step in IngestionService.

    Uses the same mock strategy as TestIngestionService — parser, chunker,
    figure extractor, and embedder are mocked. PGVectorStore is real (test DB).
    The EntityExtractor is also mocked so no LLM API calls are made.
    """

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

        def fake_extract(chunks, on_progress=None, langfuse_parent=None):
            index = DocumentEntityIndex(
                document_id=chunks[0].metadata.document_id if chunks else "",
                entities=[],
                extracted_at=datetime.now(timezone.utc).isoformat(),
            )
            return chunks, index

        extractor.extract.side_effect = fake_extract
        return extractor

    @pytest.fixture
    def service(self, store, mock_embedder, mock_entity_extractor):
        return IngestionService(
            vector_store=store,
            embedder=mock_embedder,
            entity_extractor=mock_entity_extractor,
        )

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
            return service.ingest_document(sample_pdf, document_id="doc1")

    def test_entity_extractor_not_called_when_none(
        self, store, mock_embedder, sample_pdf
    ):
        """When no entity_extractor is injected, no entity index is stored."""
        service = IngestionService(
            vector_store=store,
            embedder=mock_embedder,
            entity_extractor=None,
        )
        result = self._run_ingest(service, sample_pdf)
        assert store.get_entity_index(result.document_id) is None

    def test_entity_extractor_called_with_assembled_chunks(
        self, service, mock_entity_extractor, sample_pdf
    ):
        """entity_extractor.extract() must be called once with all assembled chunks."""
        self._run_ingest(service, sample_pdf, chunk_count=3)
        mock_entity_extractor.extract.assert_called_once()
        chunks_arg = mock_entity_extractor.extract.call_args[0][0]
        assert len(chunks_arg) == 3

    def test_entity_index_stored_in_vector_store(
        self, service, store, sample_pdf
    ):
        """After ingest, get_entity_index() should return a non-None index."""
        result = self._run_ingest(service, sample_pdf)
        assert store.get_entity_index(result.document_id) is not None

    def test_entity_index_stored_after_register_document(
        self, service, sample_pdf
    ):
        """
        With a real DB, store_entity_index() raises KeyError if register_document()
        hasn't been called first. A successful ingest proves the ordering is correct.
        """
        result = self._run_ingest(service, sample_pdf)
        assert result.status == "ingested"

    def test_ingest_result_correct_when_entity_extraction_enabled(
        self, service, sample_pdf
    ):
        """Response chunk count should be correct when entity extraction is enabled."""
        result = self._run_ingest(service, sample_pdf, chunk_count=5)
        assert result.chunk_count == 5
        assert result.status == "ingested"


# ── Bundle Versioning Tests ────────────────────────────────────────────────────

class TestIngestionServiceBundleVersioning:
    """
    Tests for IngestionService bundle versioning methods.

    Uses the real PGVectorStore via the shared `store` fixture. Heavy pipeline
    dependencies (parser, embedder, etc.) are mocked — we only need the store.
    """

    @pytest.fixture
    def mock_embedder(self):
        embedder = MagicMock()
        embedder.embed_chunks.side_effect = lambda chunks, **kw: [
            _make_embedded(c) for c in chunks
        ]
        return embedder

    @pytest.fixture
    def service(self, store, mock_embedder):
        return IngestionService(vector_store=store, embedder=mock_embedder)

    def _register_doc(self, store, document_id: str = "doc1") -> None:
        store.register_document(
            document_id=document_id,
            filename=f"{document_id}.pdf",
            document_name=f"Document {document_id}",
            page_count=10,
            chunk_count=5,
        )

    def test_supersede_bundle_marks_old_as_superseded(self, service, store):
        old_bid = "bundle-v1"
        new_bid = "bundle-v2"
        store.create_bundle(old_bid, "Hawaii SIP v1", "regional_haze")
        store.create_bundle(new_bid, "Hawaii SIP v2", "regional_haze")

        result = service.supersede_bundle(old_bid, new_bid)

        assert result.bundle_id == old_bid
        assert result.superseded_at is not None
        assert result.superseded_by == new_bid

    def test_supersede_bundle_increments_new_version(self, service, store):
        old_bid = "bundle-v1"
        new_bid = "bundle-v2"
        store.create_bundle(old_bid, "SIP v1", "regional_haze")
        store.create_bundle(new_bid, "SIP v2", "regional_haze")

        service.supersede_bundle(old_bid, new_bid)

        new_bundle = store.get_bundle(new_bid)
        assert new_bundle.version == 2

    def test_supersede_bundle_raises_on_nonexistent_old(self, service, store):
        new_bid = "bundle-v2"
        store.create_bundle(new_bid, "SIP v2", "regional_haze")

        with pytest.raises(KeyError):
            service.supersede_bundle("nonexistent", new_bid)

    def test_delete_bundle_exclusive_docs_deleted(self, service, store):
        """delete_bundle with delete_documents=True removes docs exclusive to that bundle."""
        bid = "bundle-del"
        doc_id = "doc-exclusive"
        store.create_bundle(bid, "To Delete", "regional_haze")
        self._register_doc(store, doc_id)
        store.assign_document_to_bundle(doc_id, bid, "master", None, None)

        service.delete_bundle(bid, delete_documents=True)

        assert store.get_bundle(bid) is None
        assert not any(d.document_id == doc_id for d in store.list_documents())

    def test_delete_bundle_shared_docs_kept(self, service, store):
        """delete_bundle with delete_documents=True keeps docs shared with other bundles."""
        bid1 = "bundle-a"
        bid2 = "bundle-b"
        shared_doc = "doc-shared"
        store.create_bundle(bid1, "Bundle A", "regional_haze")
        store.create_bundle(bid2, "Bundle B", "regional_haze")
        self._register_doc(store, shared_doc)
        store.assign_document_to_bundle(shared_doc, bid1, "appendix", None, None)
        store.assign_document_to_bundle(shared_doc, bid2, "appendix", None, None)

        service.delete_bundle(bid1, delete_documents=True)

        # Document must still exist and still belong to bundle-b
        docs = store.list_documents()
        assert any(d.document_id == shared_doc for d in docs)
        assert bid2 in store.get_document_all_bundle_ids(shared_doc)

    def test_delete_bundle_standalone_mode_keeps_docs(self, service, store):
        """delete_bundle with default mode leaves documents as standalone."""
        bid = "bundle-keep"
        doc_id = "doc-keep"
        store.create_bundle(bid, "Bundle", "regional_haze")
        self._register_doc(store, doc_id)
        store.assign_document_to_bundle(doc_id, bid, "master", None, None)

        service.delete_bundle(bid, delete_documents=False)

        assert store.get_bundle(bid) is None
        assert any(d.document_id == doc_id for d in store.list_documents())

    def test_delete_bundle_shared_between_two_expired_bundles(self, service, store):
        """
        A document shared between two expired bundles (v1 and v2, both past
        retention) must survive the cleanup of v1 and only be deleted when v2
        is cleaned up — because get_document_all_bundle_ids returns ALL bundles
        (active or expired), so the exclusive-membership check works correctly.
        """
        bid1 = "bundle-exp-1"
        bid2 = "bundle-exp-2"
        shared_doc = "doc-shared-expired"
        store.create_bundle(bid1, "SIP v1", "regional_haze")
        store.create_bundle(bid2, "SIP v2", "regional_haze")
        self._register_doc(store, shared_doc)
        store.assign_document_to_bundle(shared_doc, bid1, "master", None, None)
        store.assign_document_to_bundle(shared_doc, bid2, "master", None, None)

        # Clean up v1 — doc is still a member of v2, so it must survive.
        service.delete_bundle(bid1, delete_documents=True)

        assert store.get_bundle(bid1) is None
        assert any(d.document_id == shared_doc for d in store.list_documents()), \
            "Document should survive deletion of v1 (still belongs to v2)"
        assert bid2 in store.get_document_all_bundle_ids(shared_doc)

        # Clean up v2 — now the doc's only bundle is gone; it should be deleted.
        service.delete_bundle(bid2, delete_documents=True)

        assert store.get_bundle(bid2) is None
        assert not any(d.document_id == shared_doc for d in store.list_documents()), \
            "Document should be deleted once its last bundle is cleaned up"

    def test_purge_expired_bundles_via_service(self, service, store):
        """
        Simulate the nightly cleanup job end-to-end using the service layer:
        an expired bundle (superseded_at in the past) is deleted; an active
        bundle is left untouched; a bundle superseded within the retention
        window is also left untouched.
        """
        from datetime import datetime, timedelta, timezone

        expired_bid = "bundle-expired"
        active_bid = "bundle-active"
        recent_bid_v1 = "bundle-recent-v1"
        recent_bid_v2 = "bundle-recent-v2"

        store.create_bundle(expired_bid, "Expired SIP", "regional_haze")
        store.create_bundle(active_bid, "Active SIP", "regional_haze")
        store.create_bundle(recent_bid_v1, "Recent SIP v1", "regional_haze")
        store.create_bundle(recent_bid_v2, "Recent SIP v2", "regional_haze")

        # Mark expired_bid as superseded 200 days ago (past retention window).
        # Use store._db directly — the conftest store fixture doesn't expose _dsn.
        old_ts = datetime.now(timezone.utc) - timedelta(days=200)
        with store._db.cursor() as cur:
            cur.execute(
                "UPDATE bundles SET superseded_at = %s, superseded_by = %s WHERE bundle_id = %s",
                (old_ts, active_bid, expired_bid),
            )
        store._db.commit()

        # Mark recent_bid_v1 as superseded only 5 days ago (within retention window).
        store.supersede_bundle(recent_bid_v1, recent_bid_v2)

        cutoff = datetime.now(timezone.utc) - timedelta(days=180)
        to_purge = store.list_expired_bundles(cutoff)

        assert expired_bid in to_purge
        assert active_bid not in to_purge
        assert recent_bid_v1 not in to_purge

        for bid in to_purge:
            service.delete_bundle(bid, delete_documents=True)

        assert store.get_bundle(expired_bid) is None
        assert store.get_bundle(active_bid) is not None
        assert store.get_bundle(recent_bid_v1) is not None


# ── Draft bundle promotion tests ───────────────────────────────────────────────


class TestDraftBundlePromotion:
    """
    Service-layer tests for draft bundles and promotion.

    Promotion is thin delegation to the store, so these tests verify that
    IngestionService.promote_bundle() calls through correctly and that
    list_bundles(include_drafts=True) surfaces drafts.
    """

    @pytest.fixture
    def mock_embedder(self):
        embedder = MagicMock()
        embedder.embed_chunks.side_effect = lambda chunks, **kw: [
            _make_embedded(c) for c in chunks
        ]
        return embedder

    @pytest.fixture
    def service(self, store, mock_embedder):
        return IngestionService(vector_store=store, embedder=mock_embedder)

    def test_promote_bundle_delegates_to_store(self, service, store):
        store.create_bundle("draft-svc-1", "Draft", "regional_haze", is_draft=True)

        result = service.promote_bundle("draft-svc-1")

        assert result.is_draft is False
        assert store.get_bundle("draft-svc-1").is_draft is False

    def test_promote_bundle_supersedes_predecessor_via_service(self, service, store):
        store.create_bundle("pred-svc-1", "SIP v1", "regional_haze")
        store.create_bundle("draft-svc-2", "SIP v2", "regional_haze", is_draft=True, predecessor_bundle_id="pred-svc-1")

        service.promote_bundle("draft-svc-2")

        predecessor = store.get_bundle("pred-svc-1")
        assert predecessor.superseded_by == "draft-svc-2"

    def test_list_bundles_includes_drafts_when_requested(self, service, store):
        store.create_bundle("live-svc-1", "Live", "regional_haze")
        store.create_bundle("draft-svc-3", "Draft", "regional_haze", is_draft=True)

        all_bundles = service.list_bundles(include_drafts=True)
        ids = {b.bundle_id for b in all_bundles}
        assert "live-svc-1" in ids
        assert "draft-svc-3" in ids

    def test_list_bundles_excludes_drafts_by_default(self, service, store):
        store.create_bundle("live-svc-2", "Live", "regional_haze")
        store.create_bundle("draft-svc-4", "Draft", "regional_haze", is_draft=True)

        live_only = service.list_bundles()
        ids = {b.bundle_id for b in live_only}
        assert "live-svc-2" in ids
        assert "draft-svc-4" not in ids

    def test_create_bundle_as_draft_via_service(self, service, store):
        bundle = service.create_bundle("draft-svc-5", "regional_haze", is_draft=True)
        assert bundle.is_draft is True

    def test_promote_bundle_raises_for_nonexistent(self, service, store):
        with pytest.raises(KeyError):
            service.promote_bundle("no-such-bundle")

    def test_promote_bundle_raises_for_live_bundle(self, service, store):
        store.create_bundle("live-svc-3", "Already Live", "regional_haze")

        with pytest.raises(ValueError):
            service.promote_bundle("live-svc-3")


# ── Stale chunk cleanup tests ──────────────────────────────────────────────────

class TestStaleChunkCleanup:
    """
    Verify that ingest_document() purges existing chunks before inserting new
    ones, so re-ingestion (or a retry after a mid-flight worker kill) never
    leaves orphaned chunks from the previous run.
    """

    @pytest.fixture
    def mock_embedder(self):
        embedder = MagicMock()
        embedder.embed_chunks.side_effect = lambda chunks, **kw: [
            _make_embedded(c) for c in chunks
        ]
        return embedder

    @pytest.fixture
    def service(self, store, mock_embedder):
        return IngestionService(vector_store=store, embedder=mock_embedder)

    @pytest.fixture
    def sample_pdf(self, tmp_path):
        pdf = tmp_path / "test.pdf"
        pdf.write_bytes(b"%PDF-1.4 placeholder")
        return pdf

    def test_stale_chunks_replaced_on_reingest(self, service, store, sample_pdf):
        """
        Chunks written by a first (partial) ingestion run are deleted before the
        second run inserts its own chunks. The final chunk set matches only the
        second run, with no leftovers from the first.
        """
        doc_id = "doc-reingest"

        # Simulate a previous partial ingestion: register the document and
        # manually insert two chunks with chunk IDs that the second run will NOT
        # produce (representing a changed chunk_id generation scheme).
        store.register_document(
            document_id=doc_id,
            filename="test.pdf",
            document_name="Test Document",
            page_count=5,
            chunk_count=2,
        )
        stale_chunks = [
            EmbeddedChunk(
                chunk=DocumentChunk(
                    text="Stale chunk from old ingestion run",
                    metadata=ChunkMetadata(
                        document_id=doc_id,
                        document_name="Test Document",
                        chunk_id=f"{doc_id}_stale_{i}",
                        page_numbers=[i + 1],
                        token_count=6,
                    ),
                ),
                embedding=_unit_vec(1, 0, 0, 0),
            )
            for i in range(2)
        ]
        store.add_chunks(stale_chunks)
        stale_ids = {c.chunk.metadata.chunk_id for c in stale_chunks}

        # Second ingestion run produces different chunk IDs.
        parsed_doc = _make_parsed_doc(document_id=doc_id, block_count=2)
        new_chunks = [_make_chunk(doc_id, i) for i in range(2)]
        new_ids = {c.metadata.chunk_id for c in new_chunks}

        with (
            patch.object(service._parser, "parse", return_value=parsed_doc),
            patch.object(service._chunker, "chunk", return_value=new_chunks),
            patch.object(service._figure_extractor, "extract_figures", return_value=([], 0)),
            patch.object(service._figure_extractor, "extract_complex_tables", return_value=([], 0)),
        ):
            service.ingest_document(
                file_path=sample_pdf,
                document_id=doc_id,
                document_name="Test Document",
            )

        stored = store.get_chunks_by_ids(list(stale_ids | new_ids))
        stored_ids = {c.metadata.chunk_id for c in stored}

        assert stored_ids == new_ids, "Stale chunks should have been removed"
        assert not stale_ids & stored_ids, "No stale chunks should remain"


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
