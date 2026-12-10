"""Rebuild Postgres lexical and pgvector indexes from registered chunks.

The rebuild is fail-closed: it validates every current document and chunk file
before truncating the target indexes. Superseded versions are rejected rather
than silently indexed.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Callable, Iterable, Sequence

from app.services.postgres_dense import PostgresDenseIndex
from app.services.postgres_lexical import PostgresLexicalIndex

EmbeddingFunction = Callable[[list[str]], Sequence[Sequence[float]]]


def _source_key(value) -> str:
    return os.path.normcase(
        str(Path(str(value).replace("\\", "/")).resolve())
    ).replace("\\", "/")


def _chunk_records(document: dict) -> tuple[list[dict], list[dict]]:
    document_id = str(document["id"])
    if document.get("status") != "indexed" or document.get("superseded_by"):
        raise ValueError(
            f"Only current indexed documents can be rebuilt: {document_id}"
        )
    chunks_path = document.get("chunks_path")
    if not chunks_path:
        raise ValueError(f"Document has no chunks file: {document_id}")
    path = Path(chunks_path)
    if not path.is_file():
        raise FileNotFoundError(f"Chunks file not found: {path}")
    records = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(records, list):
        raise ValueError(f"Chunks file must contain a JSON array: {path}")

    chunks_file = _source_key(path)
    lexical: list[dict] = []
    texts: list[str] = []
    seen: set[str] = set()
    for chunk in records:
        text = str(chunk.get("text") or "")
        index = int(chunk["chunk_index"])
        chunk_id = f"{path.stem}-{index}"
        if chunk_id in seen:
            raise ValueError(f"Duplicate chunk id in {path}: {chunk_id}")
        seen.add(chunk_id)
        source_path = chunk.get("source_path") or document.get("extracted_text_path")
        if not source_path:
            raise ValueError(f"Chunk has no source path: {chunk_id}")
        metadata = {
            "source_path": _source_key(source_path),
            "chunk_index": index,
            "character_count": int(chunk.get("character_count", len(text))),
            "chunks_file": chunks_file,
            "document_id": document_id,
            "document_version": int(document["version"]),
            "document_name": document["original_filename"],
            "source_type": "document",
        }
        lexical.append({
            "chunk_id": chunk_id,
            "source": metadata["source_path"],
            "chunks_file": chunks_file,
            "metadata": metadata,
            "text": text,
        })
        texts.append(text)
    return lexical, [{"chunk_id": item["chunk_id"], "text": item["text"]} for item in lexical]


def _embeddings(
    chunks: list[dict], embed: EmbeddingFunction, *, batch_size: int,
) -> list[dict]:
    items = []
    for start in range(0, len(chunks), batch_size):
        batch = chunks[start:start + batch_size]
        vectors = embed([item["text"] for item in batch])
        if len(vectors) != len(batch):
            raise ValueError("Embedding function returned the wrong number of vectors.")
        for item, vector in zip(batch, vectors):
            items.append({"chunk_id": item["chunk_id"], "embedding": list(vector)})
    return items


def rebuild_search_indexes(
    postgres_url: str,
    documents: Iterable[dict],
    embed: EmbeddingFunction,
    *,
    batch_size: int = 32,
) -> dict:
    """Replace both Postgres indexes with the current registry state."""
    current = list(documents)
    lexical_records: list[dict] = []
    chunk_records: list[dict] = []
    for document in current:
        lexical, chunks = _chunk_records(document)
        lexical_records.extend(lexical)
        chunk_records.extend(chunks)

    embeddings = _embeddings(chunk_records, embed, batch_size=batch_size)

    import psycopg

    with psycopg.connect(postgres_url) as connection:
        connection.execute("TRUNCATE document_chunks, chunk_embeddings")

    lexical_index = PostgresLexicalIndex(postgres_url)
    dense_index = PostgresDenseIndex(postgres_url)
    lexical_index.upsert(lexical_records)
    dense_index.upsert(embeddings)

    with psycopg.connect(postgres_url) as connection:
        lexical_rows = connection.execute(
            "SELECT COUNT(*) FROM document_chunks"
        ).fetchone()[0]
        dense_rows = connection.execute(
            "SELECT COUNT(*) FROM chunk_embeddings"
        ).fetchone()[0]
        orphans = connection.execute(
            "SELECT COUNT(*) FROM chunk_embeddings e "
            "LEFT JOIN document_chunks d USING (chunk_id) WHERE d.chunk_id IS NULL"
        ).fetchone()[0]
    expected = len(lexical_records)
    if lexical_rows != expected or dense_rows != expected or orphans:
        raise RuntimeError(
            "Search rebuild verification failed: "
            f"expected={expected} lexical={lexical_rows} dense={dense_rows} orphans={orphans}"
        )

    return {
        "documents": len(current),
        "chunks": expected,
        "lexical_rows": lexical_rows,
        "dense_rows": dense_rows,
        "orphans": orphans,
        "superseded_excluded": True,
    }
