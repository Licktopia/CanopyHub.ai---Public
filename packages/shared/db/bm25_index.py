"""
BM25 keyword index for hybrid document retrieval.

Why BM25 alongside vector search?
  Legal documents use precise terms of art — "BART", "Four-Factor Analysis",
  "Class I area", facility names — that vector similarity can miss if the query
  words don't happen to be semantically close to the stored embeddings.
  BM25 is a classic TF-IDF variant that matches on exact and near-exact terms.
  Combining both (hybrid search) gives better recall than either method alone.

Why rank_bm25?
  Simple, no external dependencies, pure Python. For Phase 1-3 it's sufficient.
  Phase 4 may add BM25S or SPLADE (sparse neural retrieval) for better precision.

Persistence:
  BM25 has no built-in persistence — the index lives in memory and must be rebuilt
  on every startup. We pickle the raw corpus (tokenized documents + chunk IDs +
  document→index mapping) and rebuild the BM25Okapi object on first search.
  This is safe because the corpus is plain Python lists (no model weights).

Design:
  The index stores the full corpus for correct IDF calculation (BM25 uses
  global document frequency). Per-document filtering is done *after* scoring:
  we score all chunks, then return only those belonging to the requested document.
"""

import logging
import os
import pickle
import re
from pathlib import Path

from rank_bm25 import BM25Okapi

from packages.shared.config import settings
from packages.shared.models.schemas import DocumentChunk

logger = logging.getLogger(__name__)


class BM25Index:
    """
    In-memory BM25 keyword index with disk persistence.

    The index maintains three parallel data structures:
      _corpus    — list of tokenized documents (list of word lists)
      _chunk_ids — list of chunk IDs (same order as _corpus)
      _doc_index — dict mapping document_id → list of corpus indices

    The BM25Okapi object is built lazily from _corpus on first search
    and rebuilt whenever the corpus changes (add or delete).

    Usage:
        index = BM25Index()
        index.add_chunks(chunks)
        results = index.search("Four-Factor Analysis", n_results=5)
        index.save()
    """

    _PERSIST_FILE = "bm25_index.pkl"

    def __init__(
        self,
        persist_dir: str = settings.chroma_persist_dir,
        k1: float = settings.bm25_k1,
        b: float = settings.bm25_b,
        skip_load: bool = False,
    ) -> None:
        """
        Initialize the BM25 index and optionally load previously persisted data.

        Args:
            persist_dir: Directory for the pickle file. Same as the ChromaDB
                         persist_dir so all retrieval data lives in one place.
            k1: Term frequency saturation parameter. Higher values give more weight
                to repeated terms. BM25Okapi default is 1.5. Try 1.2–2.0.
            b:  Document length normalization. 0 = no normalization, 1 = full.
                BM25Okapi default is 0.75. Legal docs are long and variable in
                length, so lower values (0.5–0.6) can help avoid penalizing
                large SIP chunks.
            skip_load: If True, skip loading the pickle file on startup. Use this
                       in the query service, which immediately calls
                       rebuild_from_vector_store() and has no use for the pickle.
                       The ingestion worker leaves this False so it maintains an
                       incremental corpus across multiple document ingestions.
        """
        self._persist_dir = Path(persist_dir)
        self._k1 = k1
        self._b = b

        # Parallel arrays: _corpus[i] corresponds to _chunk_ids[i]
        self._corpus: list[list[str]] = []        # tokenized document i
        self._chunk_ids: list[str] = []           # chunk_id for document i

        # document_id → [corpus indices for that document's chunks]
        # Allows fast filtering of BM25 results to a single document.
        self._doc_index: dict[str, list[int]] = {}

        # BM25Okapi object — built lazily, invalidated on corpus changes.
        self._bm25: BM25Okapi | None = None
        self._dirty: bool = False  # True means BM25 needs rebuilding

        if not skip_load:
            self.load()

    # ── Tokenization ──────────────────────────────────────────────────────────

    @staticmethod
    def _tokenize(text: str) -> list[str]:
        """
        Convert text to a list of lowercase tokens for BM25 indexing.

        Approach: lowercase → strip punctuation → split on whitespace.
        This preserves domain terms like "CO2", "NOx", "RPG" while removing
        noise from sentence boundaries and formatting.

        Args:
            text: Raw text content of a chunk.

        Returns:
            List of word tokens. Empty list if text has no word characters.
        """
        text = text.lower()
        text = re.sub(r"[^\w\s]", " ", text)   # replace punctuation with space
        return text.split()

    # ── BM25 Lifecycle ────────────────────────────────────────────────────────

    def _rebuild_bm25(self) -> None:
        """
        (Re)build the BM25Okapi index from the current corpus.

        BM25Okapi takes the full corpus at construction time to compute IDF
        (inverse document frequency) across all documents. This is why we can't
        add documents incrementally — the IDF values change with each addition.
        For our use case (ingest once, search many times), this is fine.
        """
        if not self._corpus:
            self._bm25 = None
        else:
            logger.debug("Building BM25 index over %d documents", len(self._corpus))
            self._bm25 = BM25Okapi(self._corpus, k1=self._k1, b=self._b)
        self._dirty = False

    # ── Write Operations ──────────────────────────────────────────────────────

    def add_chunks(self, chunks: list[DocumentChunk]) -> None:
        """
        Add document chunks to the index.

        After calling add_chunks(), call save() to persist the updated index to disk.
        The BM25 object is not rebuilt immediately — it will be rebuilt lazily on
        the next search call.

        Args:
            chunks: DocumentChunk objects (plain text + metadata, no embeddings).
        """
        for chunk in chunks:
            idx = len(self._corpus)
            self._corpus.append(self._tokenize(chunk.text))
            self._chunk_ids.append(chunk.metadata.chunk_id)

            doc_id = chunk.metadata.document_id
            if doc_id not in self._doc_index:
                self._doc_index[doc_id] = []
            self._doc_index[doc_id].append(idx)

        self._dirty = True
        logger.debug("Added %d chunks to BM25 corpus (total: %d)", len(chunks), len(self._corpus))

    def delete_document(self, document_id: str) -> None:
        """
        Remove all chunks for a document from the index.

        This requires rebuilding the corpus arrays because BM25 uses integer
        indices into the corpus. After deletion, the remaining documents are
        re-indexed and _doc_index is updated accordingly.

        After calling delete_document(), call save() to persist the changes.

        Args:
            document_id: The document whose chunks should be removed.
        """
        if document_id not in self._doc_index:
            logger.debug("delete_document: document %s not in BM25 index", document_id)
            return

        indices_to_remove = set(self._doc_index.pop(document_id))

        # Rebuild corpus and chunk_ids, skipping the removed indices.
        # Track the old_idx → new_idx mapping so we can update other documents' indices.
        new_corpus: list[list[str]] = []
        new_chunk_ids: list[str] = []
        index_map: dict[int, int] = {}  # old_idx → new_idx

        for old_idx, (tokens, chunk_id) in enumerate(zip(self._corpus, self._chunk_ids)):
            if old_idx not in indices_to_remove:
                new_idx = len(new_corpus)
                index_map[old_idx] = new_idx
                new_corpus.append(tokens)
                new_chunk_ids.append(chunk_id)

        # Update every other document's index list with the new positions.
        for doc_id, old_indices in self._doc_index.items():
            self._doc_index[doc_id] = [index_map[i] for i in old_indices if i in index_map]

        self._corpus = new_corpus
        self._chunk_ids = new_chunk_ids
        self._dirty = True
        logger.info(
            "Removed %d chunks for document %s from BM25 index",
            len(indices_to_remove), document_id,
        )

    # ── Search ─────────────────────────────────────────────────────────────────

    def search(
        self,
        query: str,
        n_results: int = 10,
        document_id: str | None = None,
    ) -> list[tuple[str, float]]:
        """
        Score all chunks against the query and return the top-k matches.

        BM25 scores are relative (higher = more relevant) but not normalized.
        Chunks with a score of 0 are excluded — they share no tokens with the query.

        Args:
            query:       The user's natural-language query string.
            n_results:   Maximum number of (chunk_id, score) pairs to return.
            document_id: If provided, restrict results to this document only.
                         If None, search across all documents.

        Returns:
            List of (chunk_id, score) tuples sorted by score descending.
            May be shorter than n_results if fewer relevant chunks exist.
        """
        if self._dirty:
            self._rebuild_bm25()

        if self._bm25 is None:
            return []

        tokens = self._tokenize(query)
        if not tokens:
            return []

        # get_scores returns a numpy array with one score per corpus document
        scores = self._bm25.get_scores(tokens)

        if document_id is not None:
            # Filter to only corpus indices belonging to this document
            indices = self._doc_index.get(document_id, [])
            scored = [(i, float(scores[i])) for i in indices]
        else:
            scored = [(i, float(scores[i])) for i in range(len(scores))]

        # Sort descending and take top-k with positive scores
        scored.sort(key=lambda x: x[1], reverse=True)
        return [
            (self._chunk_ids[i], score)
            for i, score in scored[:n_results]
            if score > 0.0
        ]

    # ── Persistence ────────────────────────────────────────────────────────────

    def save(self) -> None:
        """
        Pickle the corpus data to disk.

        We persist _corpus, _chunk_ids, and _doc_index — not the BM25Okapi object
        itself (which contains numpy arrays and is larger). The BM25 object is
        rebuilt from the corpus on first search after loading.

        Called by IngestionService after add_chunks() and delete_document().
        """
        self._persist_dir.mkdir(parents=True, exist_ok=True)
        path = self._persist_dir / self._PERSIST_FILE
        tmp_path = path.with_suffix(".pkl.tmp")
        data = {
            "corpus":     self._corpus,
            "chunk_ids":  self._chunk_ids,
            "doc_index":  self._doc_index,
        }
        # Write to a temp file first, then atomically rename.
        # os.replace() is atomic on both POSIX and Windows — if the process is
        # killed mid-write the original .pkl is untouched; the .tmp is discarded.
        with open(tmp_path, "wb") as f:
            pickle.dump(data, f)
        os.replace(tmp_path, path)
        logger.info(
            "BM25 index saved: %s (%d docs, %d chunks)",
            path, len(self._doc_index), len(self._corpus),
        )

    def load(self) -> bool:
        """
        Load a previously persisted BM25 index from disk.

        Called at startup. If no persisted file exists (first run), returns False
        and the index starts empty — that's normal.

        Returns:
            True if the index was successfully loaded, False otherwise.
        """
        path = self._persist_dir / self._PERSIST_FILE
        if not path.exists():
            logger.debug("No persisted BM25 index found at %s", path)
            return False

        try:
            with open(path, "rb") as f:
                data = pickle.load(f)
            self._corpus = data["corpus"]
            self._chunk_ids = data["chunk_ids"]
            self._doc_index = data["doc_index"]
            self._dirty = True  # BM25Okapi will be rebuilt on first search
            logger.info(
                "BM25 index loaded: %s (%d docs, %d chunks)",
                path, len(self._doc_index), len(self._corpus),
            )
            return True
        except Exception as exc:
            logger.warning("Failed to load BM25 index from %s: %s", path, exc)
            return False

    def rebuild_from_vector_store(self, vector_store: "ChromaVectorStore") -> None:
        """
        Replace the in-memory corpus by fetching all chunks from ChromaDB.

        Called by the query service at startup so BM25 reflects the current state
        of ChromaDB regardless of what the ingestion worker has written to the pickle
        file since the query service last ran. The pickle is not touched — it remains
        the ingestion worker's source of truth for maintaining IDF coherence across
        multiple document ingestions.

        Why not just load the pickle?
          The pickle is written by the Celery ingestion worker in a separate process.
          With shared volumes the query service *could* read it, but it would only
          reflect the state at startup — any document ingested while the query service
          is running would be invisible to BM25 until the next restart. Rebuilding
          from ChromaDB is no worse (both approaches give a point-in-time snapshot at
          startup), and it removes the dependency on the pickle file entirely for the
          query service.

        Args:
            vector_store: An initialised ChromaVectorStore to fetch chunks from.
        """
        from packages.shared.db.vector_store import ChromaVectorStore  # local import avoids circular dep

        chunks = vector_store.get_all_chunks()

        # Reset in-memory state
        self._corpus = []
        self._chunk_ids = []
        self._doc_index = {}
        self._bm25 = None
        self._dirty = False

        if not chunks:
            logger.info("BM25 rebuild: ChromaDB is empty — starting with empty index")
            return

        for chunk in chunks:
            idx = len(self._corpus)
            self._corpus.append(self._tokenize(chunk.text))
            self._chunk_ids.append(chunk.metadata.chunk_id)
            doc_id = chunk.metadata.document_id
            if doc_id not in self._doc_index:
                self._doc_index[doc_id] = []
            self._doc_index[doc_id].append(idx)

        self._dirty = True  # BM25Okapi rebuilt lazily on first search
        logger.info(
            "BM25 rebuilt from ChromaDB: %d documents, %d chunks",
            len(self._doc_index), len(self._corpus),
        )

    # ── Introspection ──────────────────────────────────────────────────────────

    @property
    def document_count(self) -> int:
        """Number of documents currently in the index."""
        return len(self._doc_index)

    @property
    def chunk_count(self) -> int:
        """Total number of chunks in the corpus."""
        return len(self._corpus)
