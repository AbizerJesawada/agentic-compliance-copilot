"""Postgres/pgvector dense search for the multi-replica branch.

The embedding model still produces 384-dimensional MiniLM vectors. This adapter
stores only the vectors; RRF fusion and application wiring are separate.
"""

from __future__ import annotations

from typing import Protocol, Sequence


class DenseIndex(Protocol):
    def upsert(self, items: list[dict]) -> int: ...
    def delete(self, chunk_ids: Sequence[str]) -> int: ...
    def search(self, embedding: Sequence[float], *, top_k: int = 10) -> list[dict]: ...


class PostgresDenseIndex:
    def __init__(self, url: str):
        self.url = url

    def _connect(self):
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as error:
            raise RuntimeError(
                "psycopg is required for the Postgres dense index. "
                "Install backend/requirements-scaling.txt."
            ) from error
        return psycopg.connect(self.url, row_factory=dict_row)

    @staticmethod
    def _literal(embedding: Sequence[float]) -> str:
        if len(embedding) != 384:
            raise ValueError("Expected a 384-dimensional embedding.")
        return "[" + ",".join(f"{value:.8f}" for value in embedding) + "]"

    def upsert(self, items: list[dict]) -> int:
        if not items:
            return 0
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO chunk_embeddings (chunk_id, embedding) VALUES (%s, %s::vector) "
                "ON CONFLICT (chunk_id) DO UPDATE SET embedding = EXCLUDED.embedding",
                [(item["chunk_id"], self._literal(item["embedding"])) for item in items],
            )
        return len(items)

    def delete(self, chunk_ids: Sequence[str]) -> int:
        if not chunk_ids:
            return 0
        with self._connect() as connection:
            result = connection.execute(
                "DELETE FROM chunk_embeddings WHERE chunk_id = ANY(%s)", (list(chunk_ids),),
            )
        return result.rowcount

    def search(self, embedding: Sequence[float], *, top_k: int = 10) -> list[dict]:
        literal = self._literal(embedding)
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT chunk_id, embedding <=> %s::vector AS distance "
                "FROM chunk_embeddings ORDER BY distance, chunk_id LIMIT %s",
                (literal, min(max(top_k, 1), 100)),
            ).fetchall()
        return [
            {"id": row["chunk_id"], "distance": float(row["distance"])}
            for row in rows
        ]

    def search_detailed(self, embedding: Sequence[float], *, top_k: int = 10) -> list[dict]:
        literal = self._literal(embedding)
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT e.chunk_id, d.text, d.source, d.chunks_file, d.metadata, "
                "e.embedding <=> %s::vector AS distance "
                "FROM chunk_embeddings e JOIN document_chunks d USING (chunk_id) "
                "ORDER BY distance, e.chunk_id LIMIT %s",
                (literal, min(max(top_k, 1), 100)),
            ).fetchall()
        return [
            {
                "id": row["chunk_id"], "text": row["text"],
                "source_path": row["source"], "chunks_file": row["chunks_file"],
                "metadata": row["metadata"], "distance": float(row["distance"]),
            }
            for row in rows
        ]
