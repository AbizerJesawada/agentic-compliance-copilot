"""Coordinated dense/FTS indexes; registry state is authoritative at read time."""
import json
import os
import re
import sqlite3
from contextlib import ExitStack, contextmanager
from functools import lru_cache
from pathlib import Path
from threading import RLock, local

from app.core.config import settings
from app.services.document_registry import retrieval_documents

import chromadb
from chromadb.utils import embedding_functions

CHROMA_DIR = settings.chroma_dir
COLLECTION_NAME = "compliance_documents"
MAX_CANDIDATES = 512


class SQLiteIndexLock:
    """Reentrant thread lock plus crash-released, cross-process SQLite lease.

    Only the outermost entry opens a dedicated connection/BEGIN IMMEDIATE in
    the current CHROMA_DIR. Never share the connection with registry or FTS
    transactions: those must commit normally while this lease remains held.
    The embedded Chroma client also lives inside this lease. Serializing
    requests alone is insufficient: a persistent Rust client can retain an
    in-memory index that predates a different process's committed writes.
    """

    def __init__(self, timeout_seconds: float = 30):
        if not 0 < timeout_seconds <= 30:
            raise ValueError("Index lock timeout must be greater than 0 and at most 30 seconds.")
        self.timeout_seconds = timeout_seconds
        self._mutex = RLock()
        self._state = local()

    def __enter__(self):
        if not self._mutex.acquire(timeout=self.timeout_seconds):
            raise TimeoutError("The document index is busy; retry later.")
        depth = getattr(self._state, "depth", 0)
        if depth:
            self._state.depth = depth + 1
            return self
        resources = ExitStack()
        try:
            directory = Path(CHROMA_DIR).resolve()
            directory.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(directory / "index-write-lock.sqlite3", timeout=self.timeout_seconds)
            resources.callback(db.close)
            db.execute(f"PRAGMA busy_timeout={int(self.timeout_seconds * 1000)}")
            db.execute("BEGIN IMMEDIATE")
            resources.callback(db.rollback)
            self._state.connection = db
            self._state.resources = resources
            self._state.directory = directory
            self._state.collection = None
            self._state.depth = 1
            return self
        except BaseException:
            try:
                resources.close()
            finally:
                self._mutex.release()
            raise

    def collection(self):
        if not getattr(self._state, "depth", 0):
            raise RuntimeError("Chroma access requires the document index lease.")
        if self._state.collection is None:
            with ExitStack() as client_resources:
                client = chromadb.PersistentClient(path=str(self._state.directory))
                client_resources.callback(client.close)
                self._state.collection = client.get_or_create_collection(
                    name=COLLECTION_NAME, embedding_function=_embedding_function(),
                )
                # LIFO cleanup closes the client before SQLite releases the lease.
                self._state.resources.callback(client_resources.pop_all().close)
        return self._state.collection

    def __exit__(self, exc_type, exc_value, traceback):
        try:
            self._state.depth -= 1
            if self._state.depth == 0:
                resources = self._state.resources
                del self._state.connection, self._state.resources, self._state.directory, self._state.collection
                resources.close()
        finally:
            self._mutex.release()
        return False


INDEX_WRITE_LOCK = SQLiteIndexLock()


@lru_cache(maxsize=1)
def _embedding_function():
    # The embedding model can stay warm; only the persisted index handle must close.
    return embedding_functions.SentenceTransformerEmbeddingFunction(model_name="all-MiniLM-L6-v2")


def warm_embedding_model() -> None:
    """Load the model before a caller takes the cross-process index lock."""
    _embedding_function()


def get_collection():
    return INDEX_WRITE_LOCK.collection()


def source_key(value) -> str:
    """Normalize legacy slash/relative aliases, not basenames (which collide)."""
    return os.path.normcase(str(Path(str(value).replace("\\", "/")).resolve())).replace("\\", "/")


def _aliases(paths) -> list[str]:
    return sorted({value for path in paths for version in (Path(path), Path(path).resolve())
                   for value in (str(version), version.as_posix(), source_key(version))})


@contextmanager
def _lexical_db():
    Path(CHROMA_DIR).mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(Path(CHROMA_DIR) / "retrieval.sqlite3", timeout=15)
    try:
        with db:
            db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS chunk_fts USING fts5("
                       "chunk_id UNINDEXED, source UNINDEXED, chunks_file UNINDEXED, "
                       "metadata UNINDEXED, text, tokenize='porter unicode61')")
            db.execute("CREATE TABLE IF NOT EXISTS retrieval_state (key TEXT PRIMARY KEY)")
            yield db
    finally:
        db.close()


def _insert_lexical(db, ids, documents, metadatas):
    db.executemany("INSERT INTO chunk_fts VALUES (?, ?, ?, ?, ?)", [
        (chunk_id, source_key(metadata.get("source_path", "")),
         source_key(metadata.get("chunks_file", "")), json.dumps(metadata), text)
        for chunk_id, text, metadata in zip(ids, documents, metadatas)
    ])


def _bootstrap_lexical(db):
    """One paginated reconciliation for pre-FTS dense installations, not per query."""
    if db.execute("SELECT 1 FROM retrieval_state WHERE key='dense_bootstrap'").fetchone():
        return
    collection = get_collection()
    offset = 0
    while True:
        batch = collection.get(limit=256, offset=offset, include=["documents", "metadatas"])
        ids = batch.get("ids", [])
        if not ids:
            break
        # New writes may already be present before this first reconciliation.
        db.executemany("DELETE FROM chunk_fts WHERE chunk_id=?", [(item,) for item in ids])
        metadatas = [item or {} for item in batch.get("metadatas", [])]
        # Canonicalize legacy relative/slash aliases once so dense prefilters can
        # match them without a collection scan on subsequent searches.
        updates = []
        update_ids = []
        for position, (chunk_id, metadata) in enumerate(zip(ids, metadatas)):
            canonical = {field: source_key(metadata[field])
                         for field in ("source_path", "chunks_file") if metadata.get(field)}
            if any(value != metadata[field] for field, value in canonical.items()):
                metadata = {**metadata, **canonical}
                metadatas[position] = metadata
                updates.append(metadata)
                update_ids.append(chunk_id)
        if update_ids:
            collection.update(ids=update_ids, metadatas=updates)
        _insert_lexical(db, ids, batch.get("documents", []), metadatas)
        offset += len(ids)
        if len(ids) < 256:
            break
    db.execute("INSERT INTO retrieval_state VALUES ('dense_bootstrap')")


def rebuild_lexical_index() -> dict:
    """Explicit offline/maintenance repair from dense metadata and text only."""
    with INDEX_WRITE_LOCK:
        with _lexical_db() as db:
            db.execute("DELETE FROM chunk_fts")
            db.execute("DELETE FROM retrieval_state WHERE key='dense_bootstrap'")
            _bootstrap_lexical(db)
            count = db.execute("SELECT count(*) FROM chunk_fts").fetchone()[0]
    return {"indexed_count": count, "retrieval_method": "fts5_rebuild"}


def _registry_context(include_history=False):
    documents = retrieval_documents(include_history=include_history)
    by_source = {}
    by_id = {}
    for document in documents:
        by_id[document["id"]] = document
        for field in ("extracted_text_path", "file_path"):
            if document.get(field):
                by_source[source_key(document[field])] = document
    return documents, by_source, by_id


def _trusted_match(match, by_source, by_id):
    metadata = match.get("metadata") or {}
    # Explicit identity must not be overridden by a coincident source alias.
    document = (by_id.get(metadata["document_id"]) if metadata.get("document_id")
                else by_source.get(source_key(metadata.get("source_path", ""))))
    if not document:
        return None
    if metadata.get("document_version") is not None:
        try:
            if int(metadata["document_version"]) != document["version"]:
                return None
        except (ValueError, TypeError):
            return None
    return {**match, "metadata": {**metadata,
        "document_id": document["id"], "document_version": document["version"],
        "document_name": document["original_filename"], "source_type": "document",
        "historical": document["status"] == "superseded",
        # No registry-backed classification administration exists yet. Legacy
        # vector fields cannot grant themselves evidentiary authority.
        "provenance_verified": False,
    }}


def index_chunks_file(chunks_path: Path, *, document: dict | None = None) -> dict:
    if settings.storage_backend == "postgres":
        from app.services.postgres_index_writes import index_chunks

        return index_chunks(chunks_path, document=document, embed=_embedding_function())
    with INDEX_WRITE_LOCK:
        return _index_chunks_file(chunks_path, document=document)


def _index_chunks_file(chunks_path: Path, *, document: dict | None = None) -> dict:
    chunks_path = Path(chunks_path)
    if not chunks_path.exists():
        raise FileNotFoundError("Chunks file not found.")
    records = json.loads(chunks_path.read_text(encoding="utf-8"))
    ids, documents, metadatas = [], [], []
    for chunk in records:
        # Validate everything before replacing either index.
        metadata = {"source_path": source_key(chunk["source_path"]),
                    "chunk_index": int(chunk["chunk_index"]),
                    "character_count": int(chunk.get("character_count", len(chunk["text"]))),
                    "chunks_file": source_key(chunks_path)}
        if document:
            metadata.update(document_id=document["id"], document_version=document["version"],
                            document_name=document["original_filename"], source_type="document")
        ids.append(f"{chunks_path.stem}-{chunk['chunk_index']}")
        documents.append(chunk["text"])
        metadatas.append(metadata)
    sources = {Path(item["source_path"]) for item in metadatas}
    if document and document.get("extracted_text_path"):
        sources.add(Path(document["extracted_text_path"]))
    filters = [{"chunks_file": {"$in": _aliases({chunks_path})}}]
    if sources:
        filters.append({"source_path": {"$in": _aliases(sources)}})
    where = filters[0] if len(filters) == 1 else {"$or": filters}
    collection = get_collection()
    # Invalidate FTS first: a failed dense write must not leave stale lexical hits.
    with _lexical_db() as db:
        _bootstrap_lexical(db)
        db.execute("DELETE FROM chunk_fts WHERE chunks_file=?", (source_key(chunks_path),))
        for source in sources:
            db.execute("DELETE FROM chunk_fts WHERE source=?", (source_key(source),))
    collection.delete(where=where)
    if ids:
        collection.upsert(ids=ids, documents=documents, metadatas=metadatas)
    with _lexical_db() as db:
        _insert_lexical(db, ids, documents, metadatas)
    return {"message": "Chunks indexed successfully" if ids else "No chunks found to index.",
            "indexed_count": len(ids), "collection": COLLECTION_NAME}


def remove_document_chunks(source: Path, chunk_files: set[Path]) -> None:
    if settings.storage_backend == "postgres":
        from app.services.postgres_index_writes import remove_chunks

        remove_chunks(source=str(source), chunk_files={str(path) for path in chunk_files})
        return
    with INDEX_WRITE_LOCK:
        if not Path(CHROMA_DIR).exists():
            return
        with _lexical_db() as db:
            _bootstrap_lexical(db)
            db.execute("DELETE FROM chunk_fts WHERE source=?", (source_key(source),))
            for path in chunk_files:
                db.execute("DELETE FROM chunk_fts WHERE chunks_file=?", (source_key(path),))
        filters = [{"source_path": {"$in": _aliases({source})}}]
        if chunk_files:
            filters.append({"chunks_file": {"$in": _aliases(chunk_files)}})
        get_collection().delete(where=filters[0] if len(filters) == 1 else {"$or": filters})


def search_lexical_chunks(query: str, top_k: int = 5, *, include_history: bool = False) -> dict:
    if settings.storage_backend == "postgres" and include_history:
        raise RuntimeError(
            "Historical search is disabled under the Postgres cutover policy; "
            "use current-only retrieval until history is backfilled."
        )
    if settings.storage_backend == "postgres" and not include_history:
        from app.services.postgres_lexical import PostgresLexicalIndex

        limit = max(1, min(int(top_k), MAX_CANDIDATES))
        with INDEX_WRITE_LOCK:
            _, by_source, by_id = _registry_context(False)
            if not by_source:
                return {"query": query, "matches": []}
            hits = PostgresLexicalIndex(settings.postgres_url).search(query, top_k=limit)
            matches = [
                match for hit in hits
                for match in [_trusted_match(hit, by_source, by_id)] if match
            ]
            return {"query": query, "matches": matches}
    # Never pass user syntax to MATCH. OR quoted tokens supports punctuation and
    # arbitrary FTS operators safely, and caps query parsing work.
    tokens = list(dict.fromkeys(re.findall(r"[^\W_]+", query[:8192].lower(), re.UNICODE)))[:64]
    if not tokens:
        return {"query": query, "matches": []}
    expression = " OR ".join('"' + token.replace('"', '""') + '"' for token in tokens)
    limit = max(1, min(int(top_k), MAX_CANDIDATES))
    with INDEX_WRITE_LOCK:
        _, by_source, by_id = _registry_context(include_history)
        if not by_source:
            return {"query": query, "matches": []}
        with _lexical_db() as db:
            _bootstrap_lexical(db)
            db.execute("CREATE TEMP TABLE eligible_sources (source TEXT PRIMARY KEY, document_id TEXT, version INTEGER)")
            db.executemany("INSERT INTO eligible_sources VALUES (?, ?, ?)",
                           [(key, document["id"], document["version"]) for key, document in by_source.items()])
            rows = db.execute(
                "SELECT chunk_id, text, metadata, bm25(chunk_fts) FROM chunk_fts "
                "JOIN eligible_sources e ON e.source = chunk_fts.source "
                "WHERE chunk_fts MATCH ? "
                "AND (json_extract(metadata, '$.document_id') IS NULL "
                "OR json_extract(metadata, '$.document_id') = e.document_id) "
                "AND (json_extract(metadata, '$.document_version') IS NULL "
                "OR CAST(json_extract(metadata, '$.document_version') AS TEXT) = CAST(e.version AS TEXT)) "
                "ORDER BY bm25(chunk_fts), chunk_id LIMIT ?", (expression, limit),
            ).fetchall()
        matches = []
        for chunk_id, text, metadata, score in rows:
            match = _trusted_match({"id": chunk_id, "text": text, "metadata": json.loads(metadata),
                                    "distance": None, "lexical_rank_score": -score}, by_source, by_id)
            if match:
                matches.append(match)
        return {"query": query, "matches": matches}


def search_similar_chunks(query: str, top_k: int = 5, *, include_history: bool = False) -> dict:
    limit = max(1, min(int(top_k), MAX_CANDIDATES))
    if settings.storage_backend == "postgres" and include_history:
        raise RuntimeError(
            "Historical search is disabled under the Postgres cutover policy; "
            "use current-only retrieval until history is backfilled."
        )
    if settings.storage_backend == "postgres" and not include_history:
        from app.services.postgres_dense import PostgresDenseIndex

        with INDEX_WRITE_LOCK:
            documents, by_source, by_id = _registry_context(False)
            if not documents:
                return {"query": query, "top_k": top_k, "matches": []}
            embedding = _embedding_function()([query])[0]
            hits = PostgresDenseIndex(settings.postgres_url).search_detailed(
                embedding, top_k=limit,
            )
            matches = [
                match for hit in hits
                for match in [_trusted_match(hit, by_source, by_id)] if match
            ]
            return {"query": query, "top_k": top_k, "matches": matches}
    with INDEX_WRITE_LOCK:
        documents, by_source, by_id = _registry_context(include_history)
        if not documents:
            return {"query": query, "top_k": top_k, "matches": []}
        with _lexical_db() as db:
            _bootstrap_lexical(db)
        # Source aliases preserve legacy indexes; post-validation rejects explicit
        # stale identities even when their path happens to coincide.
        paths = {Path(document[field]) for document in documents
                 for field in ("extracted_text_path", "file_path") if document.get(field)}
        identity_filter = {"document_id": {"$in": list(by_id)}}
        where = ({"$or": [{"source_path": {"$in": _aliases(paths)}}, identity_filter]}
                 if paths else identity_filter)
        results = get_collection().query(query_texts=[query], n_results=limit, where=where)
        matches = []
        for chunk_id, text, metadata, distance in zip(
            results.get("ids", [[]])[0], results.get("documents", [[]])[0],
            results.get("metadatas", [[]])[0], results.get("distances", [[]])[0],
        ):
            match = _trusted_match({"id": chunk_id, "text": text, "metadata": metadata,
                                    "distance": distance}, by_source, by_id)
            if match:
                matches.append(match)
        return {"query": query, "top_k": top_k, "matches": matches}
