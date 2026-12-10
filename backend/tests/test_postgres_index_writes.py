"""Postgres index write/remove contract."""

import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from app.services.postgres_index_writes import index_chunks, remove_chunks


PGVECTOR_URL = os.environ.get("COMPLIANCE_TEST_PGVECTOR_URL", "")
BASE = Path(__file__).resolve().parents[2] / "deploy" / "scaling" / "postgres"


def embed(texts):
    return [[float(len(text))] + [0.0] * 383 for text in texts]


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
class IndexWriteTests(unittest.TestCase):
    def test_index_and_remove(self):
        import psycopg

        with psycopg.connect(PGVECTOR_URL) as connection:
            connection.execute((BASE / "core.sql").read_text(encoding="utf-8"))
            connection.execute((BASE / "dense.sql").read_text(encoding="utf-8"))
            connection.execute("TRUNCATE document_chunks, chunk_embeddings")
        directory = Path(self.enterContext(TemporaryDirectory()))
        chunks = directory / "doc_chunks.json"
        chunks.write_text(json.dumps([{
            "chunk_index": 0, "text": "Synthetic chunk.", "source_path": str(directory / "doc.txt"),
        }]), encoding="utf-8")
        with patch("app.services.postgres_index_writes.settings", SimpleNamespace(
            storage_backend="postgres", postgres_url=PGVECTOR_URL,
        )):
            result = index_chunks(chunks, embed=embed)
            self.assertEqual(result["indexed_count"], 1)
            with psycopg.connect(PGVECTOR_URL) as connection:
                self.assertEqual(
                    connection.execute("SELECT COUNT(*) FROM chunk_embeddings").fetchone()[0], 1,
                )
            remove_chunks(chunk_files={str(chunks)})
            with psycopg.connect(PGVECTOR_URL) as connection:
                self.assertEqual(
                    connection.execute("SELECT COUNT(*) FROM document_chunks").fetchone()[0], 0,
                )


if __name__ == "__main__":
    unittest.main()
