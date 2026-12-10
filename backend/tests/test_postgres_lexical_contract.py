"""Contract tests for the Postgres full-text lexical index."""

import os
import unittest
from pathlib import Path

from app.services.postgres_lexical import PostgresLexicalIndex


POSTGRES_URL = os.environ.get("COMPLIANCE_TEST_POSTGRES_URL", "")
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "deploy" / "scaling" / "postgres" / "core.sql"


def chunk(chunk_id: str, text: str, *, source="doc-1.txt", chunks_file="chunks-1.json"):
    return {
        "chunk_id": chunk_id,
        "source": source,
        "chunks_file": chunks_file,
        "metadata": {"document_id": source, "chunk_index": 0},
        "text": text,
    }


def _available() -> bool:
    if not POSTGRES_URL:
        return False
    try:
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute("SELECT 1")
    except Exception:
        return False
    return True


@unittest.skipUnless(_available(), "set COMPLIANCE_TEST_POSTGRES_URL and install requirements-scaling")
class PostgresLexicalIndexTests(unittest.TestCase):
    def setUp(self):
        import psycopg

        with psycopg.connect(POSTGRES_URL) as connection:
            connection.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
            connection.execute("TRUNCATE document_chunks")
        self.index = PostgresLexicalIndex(POSTGRES_URL)

    def test_upsert_and_search(self):
        count = self.index.upsert([
            chunk("c1", "All vendors must report data breaches within 72 hours."),
            chunk("c2", "Vendors must encrypt sensitive data before storing it."),
            chunk("c3", "Records must be retained for seven years."),
        ])
        self.assertEqual(count, 3)
        matches = self.index.search("vendor breach", top_k=5)
        self.assertEqual(matches[0]["id"], "c1")
        self.assertEqual(matches[0]["metadata"]["document_id"], "doc-1.txt")
        self.assertGreater(matches[0]["rank"], 0)

    def test_reindex_is_idempotent_and_replaces_text(self):
        self.index.upsert([chunk("c1", "The supplier must report breaches within 72 hours.")])
        self.index.upsert([chunk("c1", "The supplier must encrypt records at rest.")])
        self.assertEqual(self.index.search("breach"), [])
        matches = self.index.search("encrypt")
        self.assertEqual([item["id"] for item in matches], ["c1"])

    def test_delete_by_chunks_file_and_source(self):
        self.index.upsert([
            chunk("c1", "breach notice", chunks_file="a.json", source="doc-a"),
            chunk("c2", "breach notice", chunks_file="b.json", source="doc-b"),
        ])
        self.assertEqual(self.index.delete(chunks_file="a.json"), 1)
        self.assertEqual([item["id"] for item in self.index.search("breach")], ["c2"])
        self.assertEqual(self.index.delete(source="doc-b"), 1)
        self.assertEqual(self.index.search("breach"), [])

    def test_empty_and_miss_queries(self):
        self.index.upsert([chunk("c1", "breach notice")])
        self.assertEqual(self.index.search("   "), [])
        self.assertEqual(self.index.search("unrelated-widget"), [])
        self.assertEqual(self.index.upsert([]), 0)

    def test_ranking_prefers_more_relevant_chunk(self):
        self.index.upsert([
            chunk("low", "A breach may require a report."),
            chunk("high", "A breach report must be filed. The breach report includes the breach scope."),
        ])
        matches = self.index.search("breach report", top_k=2)
        self.assertEqual(matches[0]["id"], "high")


if __name__ == "__main__":
    unittest.main()
