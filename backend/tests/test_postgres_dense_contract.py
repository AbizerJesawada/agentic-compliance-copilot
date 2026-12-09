"""Contract tests for the pgvector dense index."""

import os
import unittest
from pathlib import Path

from app.services.postgres_dense import PostgresDenseIndex


PGVECTOR_URL = os.environ.get("COMPLIANCE_TEST_PGVECTOR_URL", "")
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "deploy" / "scaling" / "postgres" / "dense.sql"


def vector(primary: int, secondary: int | None = None, weight: float = 0.5):
    values = [0.0] * 384
    values[primary] = 1.0
    if secondary is not None:
        values[secondary] = weight
    return values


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
class PostgresDenseIndexTests(unittest.TestCase):
    def setUp(self):
        import psycopg

        with psycopg.connect(PGVECTOR_URL) as connection:
            connection.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
            connection.execute("TRUNCATE chunk_embeddings")
        self.index = PostgresDenseIndex(PGVECTOR_URL)

    def test_upsert_and_search_order(self):
        self.assertEqual(self.index.upsert([
            {"chunk_id": "far", "embedding": vector(1)},
            {"chunk_id": "near", "embedding": vector(0)},
            {"chunk_id": "middle", "embedding": vector(0, 1, 0.5)},
        ]), 3)
        matches = self.index.search(vector(0), top_k=3)
        self.assertEqual([item["id"] for item in matches], ["near", "middle", "far"])
        self.assertAlmostEqual(matches[0]["distance"], 0.0, places=5)

    def test_upsert_replaces_embedding(self):
        self.index.upsert([{"chunk_id": "c1", "embedding": vector(0)}])
        self.index.upsert([{"chunk_id": "c1", "embedding": vector(1)}])
        self.assertEqual(self.index.search(vector(1), top_k=1)[0]["id"], "c1")
        self.assertGreater(self.index.search(vector(0), top_k=1)[0]["distance"], 0.9)

    def test_delete(self):
        self.index.upsert([
            {"chunk_id": "c1", "embedding": vector(0)},
            {"chunk_id": "c2", "embedding": vector(1)},
        ])
        self.assertEqual(self.index.delete(["c1"]), 1)
        self.assertEqual([item["id"] for item in self.index.search(vector(0), top_k=5)], ["c2"])
        self.assertEqual(self.index.delete([]), 0)

    def test_invalid_dimension_and_empty_input(self):
        with self.assertRaises(ValueError):
            self.index.search([0.0] * 383)
        self.assertEqual(self.index.upsert([]), 0)
        with self.assertRaises(ValueError):
            self.index.upsert([{"chunk_id": "bad", "embedding": [0.0] * 383}])


if __name__ == "__main__":
    unittest.main()
