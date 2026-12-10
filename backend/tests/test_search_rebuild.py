"""Tests for rebuilding Postgres lexical and pgvector indexes."""

import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from app.services.postgres_dense import PostgresDenseIndex
from app.services.postgres_lexical import PostgresLexicalIndex
from app.services.search_rebuild import rebuild_search_indexes


PGVECTOR_URL = os.environ.get("COMPLIANCE_TEST_PGVECTOR_URL", "")
BASE = Path(__file__).resolve().parents[2] / "deploy" / "scaling" / "postgres"


def embed(texts):
    vectors = []
    for text in texts:
        vector = [0.0] * 384
        vector[0] = float(len(text))
        vectors.append(vector)
    return vectors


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
class SearchRebuildTests(unittest.TestCase):
    def setUp(self):
        import psycopg

        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.extracted = self.directory / "policy.txt"
        self.extracted.write_text("Vendor breach policy.", encoding="utf-8")
        self.chunks = self.directory / "policy_chunks.json"
        self.chunks.write_text(json.dumps([
            {
                "chunk_index": 0,
                "character_count": 22,
                "text": "Vendor breach policy.",
                "source_path": str(self.extracted),
            },
            {
                "chunk_index": 1,
                "character_count": 15,
                "text": "Encrypt records.",
                "source_path": str(self.extracted),
            },
        ]), encoding="utf-8")
        self.document = {
            "id": str(uuid4()),
            "owner": "alice",
            "original_filename": "policy.txt",
            "extracted_text_path": str(self.extracted),
            "chunks_path": str(self.chunks),
            "status": "indexed",
            "version": 1,
            "superseded_by": None,
        }
        with psycopg.connect(PGVECTOR_URL) as connection:
            connection.execute((BASE / "core.sql").read_text(encoding="utf-8"))
            connection.execute((BASE / "dense.sql").read_text(encoding="utf-8"))
            connection.execute("TRUNCATE document_chunks, chunk_embeddings")

    def _stale_row(self):
        self.lexical = PostgresLexicalIndex(PGVECTOR_URL)
        self.dense = PostgresDenseIndex(PGVECTOR_URL)
        self.lexical.upsert([{
            "chunk_id": "stale-0",
            "source": "stale",
            "chunks_file": "stale.json",
            "metadata": {"document_id": "stale"},
            "text": "Stale superseded content.",
        }])
        self.dense.upsert([{"chunk_id": "stale-0", "embedding": [0.0] * 384}])

    def test_rebuild_replaces_indexes_and_excludes_stale_rows(self):
        self._stale_row()
        report = rebuild_search_indexes(PGVECTOR_URL, [self.document], embed)
        self.assertEqual(report["documents"], 1)
        self.assertEqual(report["chunks"], 2)
        self.assertEqual(report["lexical_rows"], 2)
        self.assertEqual(report["dense_rows"], 2)
        self.assertEqual(report["orphans"], 0)
        self.assertTrue(report["superseded_excluded"])

        self.assertEqual(self.lexical.search("stale"), [])
        matches = self.lexical.search("breach")
        self.assertEqual([item["id"] for item in matches], [f"{self.chunks.stem}-0"])
        self.assertEqual(matches[0]["metadata"]["document_id"], self.document["id"])
        self.assertEqual(matches[0]["metadata"]["document_version"], 1)
        self.assertEqual(matches[0]["metadata"]["document_name"], "policy.txt")
        self.assertEqual(len(self.dense.search([0.0] * 384, top_k=10)), 2)

    def test_rebuild_is_idempotent(self):
        first = rebuild_search_indexes(PGVECTOR_URL, [self.document], embed)
        second = rebuild_search_indexes(PGVECTOR_URL, [self.document], embed)
        self.assertEqual(first, second)

    def test_superseded_document_is_rejected_before_index_reset(self):
        self._stale_row()
        superseded = {**self.document, "superseded_by": str(uuid4())}
        with self.assertRaises(ValueError):
            rebuild_search_indexes(PGVECTOR_URL, [superseded], embed)
        self.assertEqual(len(self.lexical.search("stale")), 1)

    def test_missing_chunks_file_is_rejected_before_index_reset(self):
        self._stale_row()
        missing = {**self.document, "chunks_path": str(self.directory / "missing.json")}
        with self.assertRaises(FileNotFoundError):
            rebuild_search_indexes(PGVECTOR_URL, [missing], embed)
        self.assertEqual(len(self.lexical.search("stale")), 1)

    def test_empty_registry_clears_indexes(self):
        self._stale_row()
        report = rebuild_search_indexes(PGVECTOR_URL, [], embed)
        self.assertEqual(report["chunks"], 0)
        self.assertEqual(self.lexical.search("stale"), [])


if __name__ == "__main__":
    unittest.main()
