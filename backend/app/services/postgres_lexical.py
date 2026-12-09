"""Postgres full-text lexical search for the multi-replica branch.

Replaces the SQLite FTS5 channel with a tsvector/GIN index. The dense channel
and RRF wiring still need pgvector/server Chroma; this adapter is not wired.
"""

from __future__ import annotations

from typing import Protocol


class LexicalIndex(Protocol):
    def upsert(self, chunks: list[dict]) -> int: ...
    def delete(self, *, chunks_file: str | None = None, source: str | None = None) -> int: ...
    def search(self, query: str, *, top_k: int = 10) -> list[dict]: ...


class PostgresLexicalIndex:
    def __init__(self, url: str):
        self.url = url

    def _connect(self):
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as error:
            raise RuntimeError(
                "psycopg is required for the Postgres lexical index. "
                "Install backend/requirements-scaling.txt."
            ) from error
        return psycopg.connect(self.url, row_factory=dict_row)

    def upsert(self, chunks: list[dict]) -> int:
        from psycopg.types.json import Jsonb

        if not chunks:
            return 0
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO document_chunks (chunk_id, source, chunks_file, metadata, text) "
                "VALUES (%s, %s, %s, %s, %s) "
                "ON CONFLICT (chunk_id) DO UPDATE SET source = EXCLUDED.source, "
                "chunks_file = EXCLUDED.chunks_file, metadata = EXCLUDED.metadata, "
                "text = EXCLUDED.text",
                [
                    (chunk["chunk_id"], chunk["source"], chunk["chunks_file"],
                     Jsonb(chunk.get("metadata") or {}), chunk["text"])
                    for chunk in chunks
                ],
            )
        return len(chunks)

    def delete(self, *, chunks_file: str | None = None, source: str | None = None) -> int:
        if not chunks_file and not source:
            raise ValueError("A chunks_file or source is required for deletion.")
        clauses, parameters = [], []
        if chunks_file:
            clauses.append("chunks_file = %s")
            parameters.append(chunks_file)
        if source:
            clauses.append("source = %s")
            parameters.append(source)
        with self._connect() as connection:
            result = connection.execute(
                f"DELETE FROM document_chunks WHERE {' OR '.join(clauses)}", tuple(parameters),
            )
        return result.rowcount

    def search(self, query: str, *, top_k: int = 10) -> list[dict]:
        if not query.strip():
            return []
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT chunk_id, source, chunks_file, metadata, text, "
                "ts_rank_cd(tsv, q) AS rank "
                "FROM document_chunks, websearch_to_tsquery('english', %s) AS q "
                "WHERE tsv @@ q ORDER BY rank DESC, chunk_id LIMIT %s",
                (query, min(max(top_k, 1), 100)),
            ).fetchall()
        return [
            {
                "id": row["chunk_id"],
                "source_path": row["source"],
                "chunks_file": row["chunks_file"],
                "metadata": row["metadata"],
                "text": row["text"],
                "rank": float(row["rank"]),
            }
            for row in rows
        ]
