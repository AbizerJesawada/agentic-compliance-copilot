"""Hybrid lexical + pgvector search for the multi-replica branch.

Both channels come from Postgres; fusion reuses the shipped weighted RRF and
bounded candidate logic. Embedding generation and API wiring are separate.
"""

from __future__ import annotations

from typing import Sequence

from app.retrieval.service import (
    DEFAULT_KEYWORD_WEIGHT,
    DEFAULT_SEMANTIC_WEIGHT,
    fuse_matches,
)
from app.services.postgres_dense import PostgresDenseIndex
from app.services.postgres_lexical import PostgresLexicalIndex


class PostgresHybridSearch:
    def __init__(self, url: str):
        self.url = url
        self.lexical = PostgresLexicalIndex(url)
        self.dense = PostgresDenseIndex(url)

    def _connect(self):
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as error:
            raise RuntimeError(
                "psycopg is required for Postgres hybrid search. "
                "Install backend/requirements-scaling.txt."
            ) from error
        return psycopg.connect(self.url, row_factory=dict_row)

    def search(
        self,
        query: str,
        embedding: Sequence[float],
        *,
        top_k: int = 5,
        candidate_count: int = 40,
        semantic_weight: float = DEFAULT_SEMANTIC_WEIGHT,
        keyword_weight: float = DEFAULT_KEYWORD_WEIGHT,
    ) -> list[dict]:
        candidates = max(candidate_count, top_k)
        lexical_matches = self.lexical.search(query, top_k=candidates)
        dense_matches = self.dense.search(embedding, top_k=candidates)
        dense_ids = [item["id"] for item in dense_matches]
        rows = {}
        if dense_ids:
            with self._connect() as connection:
                for row in connection.execute(
                    "SELECT chunk_id, source, chunks_file, metadata, text "
                    "FROM document_chunks WHERE chunk_id = ANY(%s)",
                    (dense_ids,),
                ).fetchall():
                    rows[row["chunk_id"]] = row

        merged: dict[str, dict] = {}
        for item in lexical_matches:
            merged[item["id"]] = {
                "id": item["id"],
                "text": item["text"],
                "metadata": item.get("metadata") or {},
                "source_path": item.get("source_path"),
                "chunks_file": item.get("chunks_file"),
            }
        for item in dense_matches:
            row = rows.get(item["id"])
            if row is None:
                continue
            match = merged.setdefault(item["id"], {
                "id": item["id"],
                "text": row["text"],
                "metadata": row["metadata"],
                "source_path": row["source"],
                "chunks_file": row["chunks_file"],
            })
            match["distance"] = item["distance"]

        return fuse_matches(
            query,
            list(merged.values()),
            top_k=top_k,
            use_rerank=False,
            semantic_weight=semantic_weight,
            keyword_weight=keyword_weight,
        )
