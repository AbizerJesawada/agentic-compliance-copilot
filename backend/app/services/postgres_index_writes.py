"""Postgres lexical/pgvector writes for newly uploaded or removed chunks."""

from __future__ import annotations

import json
from pathlib import Path

from app.core.config import settings
from app.services.postgres_dense import PostgresDenseIndex
from app.services.postgres_lexical import PostgresLexicalIndex


def _ids_for(connection, *, chunks_file: str | None = None, source: str | None = None):
    clauses, args = [], []
    if chunks_file:
        clauses.append("chunks_file = %s")
        args.append(chunks_file)
    if source:
        clauses.append("source = %s")
        args.append(source)
    if not clauses:
        return []
    return [
        row[0] for row in connection.execute(
            f"SELECT chunk_id FROM document_chunks WHERE {' OR '.join(clauses)}",
            tuple(args),
        ).fetchall()
    ]


def index_chunks(chunks_path: Path, *, document: dict | None = None, embed) -> dict:
    import psycopg

    chunks_path = Path(chunks_path)
    records = json.loads(chunks_path.read_text(encoding="utf-8"))
    chunks_file = _source_key(chunks_path)
    lexical, texts, ids = [], [], []
    for chunk in records:
        text = str(chunk["text"])
        index = int(chunk["chunk_index"])
        metadata = {
            "source_path": _source_key(chunk["source_path"]),
            "chunk_index": index,
            "character_count": int(chunk.get("character_count", len(text))),
            "chunks_file": chunks_file,
        }
        if document:
            metadata.update(
                document_id=document["id"], document_version=document["version"],
                document_name=document["original_filename"], source_type="document",
            )
        chunk_id = f"{chunks_path.stem}-{index}"
        ids.append(chunk_id)
        texts.append(text)
        lexical.append({
            "chunk_id": chunk_id, "source": metadata["source_path"],
            "chunks_file": chunks_file, "metadata": metadata, "text": text,
        })
    with psycopg.connect(settings.postgres_url) as connection:
        old_ids = _ids_for(connection, chunks_file=chunks_file)
        if old_ids:
            connection.execute("DELETE FROM chunk_embeddings WHERE chunk_id = ANY(%s)", (old_ids,))
        connection.execute("DELETE FROM document_chunks WHERE chunks_file = %s", (chunks_file,))
    PostgresLexicalIndex(settings.postgres_url).upsert(lexical)
    if texts:
        vectors = embed(texts)
        PostgresDenseIndex(settings.postgres_url).upsert([
            {"chunk_id": chunk_id, "embedding": list(vector)}
            for chunk_id, vector in zip(ids, vectors)
        ])
    return {"message": "Chunks indexed successfully" if ids else "No chunks found to index.",
            "indexed_count": len(ids), "collection": "postgres"}


def remove_chunks(*, source: str | None = None, chunk_files: set[str] | None = None) -> None:
    import psycopg

    chunk_files = chunk_files or set()
    with psycopg.connect(settings.postgres_url) as connection:
        ids = set(_ids_for(connection, source=source)) if source else set()
        for path in chunk_files:
            ids.update(_ids_for(connection, chunks_file=_source_key(path)))
        if ids:
            connection.execute("DELETE FROM chunk_embeddings WHERE chunk_id = ANY(%s)", (list(ids),))
            connection.execute("DELETE FROM document_chunks WHERE chunk_id = ANY(%s)", (list(ids),))


def _source_key(value) -> str:
    import os

    return os.path.normcase(
        str(Path(str(value).replace("\\", "/")).resolve())
    ).replace("\\", "/")
