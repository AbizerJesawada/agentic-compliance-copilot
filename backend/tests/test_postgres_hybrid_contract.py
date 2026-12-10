"""Contract tests for Postgres hybrid lexical + pgvector search."""

import os
import unittest
from pathlib import Path

from app.services.postgres_dense import PostgresDenseIndex
from app.services.postgres_hybrid import PostgresHybridSearch
from app.services.postgres_lexical import PostgresLexicalIndex


PGVECTOR_URL = os.environ.get("COMPLIANCE_TEST_PGVECTOR_URL", "")
BASE = Path(__file__).resolve().parents[2] / "deploy" / "scaling" / "postgres"


def vector(primary: int):
    values = [0.0] * 384
    values[primary] = 1.0
    return values


def chunk(chunk_id: str, text: str, *, chunks_file="chunks-1.json", source="doc-1.txt"):
    return {
        "chunk_id": chunk_id,
        "source": source,
        "chunks_file": chunks_file,
        "metadata": {"document_id": source, "chunk_index": 0},
        "text": text,
    }


def _available() -> bool:
    if not PGVECTOR_URL:
        return False
    try:
        import psycopg

        with psycopg.connect(PGVECTOR_URL) as connection:
            connection.execute("SELECT 1")
    except Exception:
        return False
    return True


@unittest.skipUnless(_available(), "set COMPLIANCE_TEST_PGVECTOR_URL and install requirements-scaling")
class PostgresHybridSearchTests(unittest.TestCase):
    def setUp(self):
        import psycopg

        with psycopg.connect(PGVECTOR_URL) as connection:
            connection.execute((BASE / "core.sql").read_text(encoding="utf-8"))
            connection.execute((BASE / "dense.sql").read_text(encoding="utf-8"))
            connection.execute("TRUNCATE document_chunks, chunk_embeddings")
        self.lexical = PostgresLexicalIndex(PGVECTOR_URL)
        self.dense = PostgresDenseIndex(PGVECTOR_URL)
        self.hybrid = PostgresHybridSearch(PGVECTOR_URL)
        self.lexical.upsert([
            chunk("c1", "All vendors must report data breaches within 72 hours."),
            chunk("c2", "Vendors must encrypt sensitive data before storing it."),
            chunk("c3", "Records must be retained for seven years."),
        ])
        self.dense.upsert([
            {"chunk_id": "c1", "embedding": vector(0)},
            {"chunk_id": "c2", "embedding": vector(1)},
            {"chunk_id": "c3", "embedding": vector(2)},
        ])

    def test_dense_detailed_returns_chunk_text(self):
        matches = self.dense.search_detailed(vector(0), top_k=1)
        self.assertEqual(matches[0]["id"], "c1")
        self.assertIn("breaches", matches[0]["text"])
        self.assertEqual(matches[0]["metadata"]["document_id"], "doc-1.txt")

    def test_fuses_lexical_and_dense_channels(self):
        matches = self.hybrid.search("breach", vector(1), top_k=3)
        self.assertEqual(set(item["id"] for item in matches[:2]), {"c1", "c2"})
        self.assertTrue(all("rrf_score" in item for item in matches))

    def test_dense_only_candidate_is_returned(self):
        matches = self.hybrid.search("unrelated-widget", vector(2), top_k=2)
        self.assertEqual(matches[0]["id"], "c3")
        self.assertIsNotNone(matches[0]["distance"])

    def test_top_k_and_empty_channels(self):
        self.assertEqual(len(self.hybrid.search("vendor breach", vector(0), top_k=1)), 1)
        self.assertEqual(self.hybrid.search("unrelated-widget", vector(2), top_k=1)[0]["id"], "c3")


if __name__ == "__main__":
    unittest.main()
