"""Offline integration tests: real SQLite registry/FTS, deterministic dense miss."""
import json
import os
import sqlite3
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.core import workspace_store
from app.retrieval import service
from app.services import document_registry as registry, vector_store as store


class DenseStub:
    def __init__(self):
        self.rows = {}
        self.get_calls = 0

    @staticmethod
    def accepts(metadata, where):
        if "$or" in where:
            return any(DenseStub.accepts(metadata, item) for item in where["$or"])
        return all(metadata.get(key) in condition["$in"] for key, condition in where.items())

    def upsert(self, ids, documents, metadatas):
        self.rows.update({key: (text, metadata) for key, text, metadata in zip(ids, documents, metadatas)})

    def update(self, ids, metadatas):
        for key, metadata in zip(ids, metadatas):
            self.rows[key] = (self.rows[key][0], metadata)

    def delete(self, where):
        self.rows = {key: item for key, item in self.rows.items() if not self.accepts(item[1], where)}

    def get(self, limit, offset, include):
        self.get_calls += 1
        rows = list(self.rows.items())[offset:offset + limit]
        return {"ids": [key for key, _ in rows], "documents": [item[0] for _, item in rows],
                "metadatas": [item[1] for _, item in rows]}

    def query(self, query_texts, n_results, where):
        # Model deliberately misses any rareterm passage, even when eligible.
        rows = [(key, item) for key, item in self.rows.items()
                if "rareterm" not in item[0] and self.accepts(item[1], where)][:n_results]
        return {"ids": [[key for key, _ in rows]], "documents": [[item[0] for _, item in rows]],
                "metadatas": [[item[1] for _, item in rows]], "distances": [[0.4] * len(rows)]}


class RetrievalHardeningTests(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[2] / ".retrieval-test-data"
        root.mkdir(exist_ok=True)
        self.directory = Path(self.enterContext(TemporaryDirectory(dir=root)))
        self.enterContext(patch.object(workspace_store, "DATABASE_PATH", self.directory / "state.sqlite3"))
        self.enterContext(patch.object(registry, "REGISTRY_FILE", self.directory / "legacy.json"))
        self.enterContext(patch.object(store, "CHROMA_DIR", self.directory / "chroma"))
        self.dense = DenseStub()
        self.enterContext(patch.object(store, "get_collection", return_value=self.dense))

    def test_index_lease_is_nested_reentrant_and_independent_objects_contend(self):
        first = store.SQLiteIndexLock(timeout_seconds=0.1)
        second = store.SQLiteIndexLock(timeout_seconds=0.1)

        def enter_second():
            with second:
                return "acquired"

        with ThreadPoolExecutor(max_workers=1) as executor:
            with first:
                connection = first._state.connection
                with first:
                    self.assertIs(first._state.connection, connection)
                with self.assertRaises(sqlite3.OperationalError):
                    executor.submit(enter_second).result(timeout=3)
            self.assertEqual(executor.submit(enter_second).result(timeout=3), "acquired")
        with self.assertRaisesRegex(RuntimeError, "operation failed"):
            with first:
                raise RuntimeError("operation failed")
        with second:
            self.assertTrue(second._state.connection.in_transaction)
        self.assertFalse(hasattr(first._state, "connection"))

    def test_index_lease_uses_dynamic_directory(self):
        first = store.SQLiteIndexLock(timeout_seconds=0.1)
        other = self.directory / "other-index"
        with first:
            with patch.object(store, "CHROMA_DIR", other):
                # Nested entry retains the original lease even if callers patch
                # configuration; the next outer entry follows the new path.
                with first:
                    self.assertFalse(other.exists())
        with patch.object(store, "CHROMA_DIR", other):
            with first:
                self.assertTrue((other / "index-write-lock.sqlite3").is_file())
        self.assertTrue((self.directory / "chroma" / "index-write-lock.sqlite3").is_file())

    def test_index_lease_process_contention_and_crash_release(self):
        marker = self.directory / "child-held.txt"
        script = """
import os, sqlite3, sys
from pathlib import Path
from app.services import vector_store as store
store.CHROMA_DIR = Path(sys.argv[1])
try:
    with store.SQLiteIndexLock(timeout_seconds=0.1):
        Path(sys.argv[2]).write_text('held', encoding='utf-8')
        os._exit(17)  # Abrupt termination: no __exit__, rollback, or close.
except sqlite3.OperationalError:
    sys.exit(23)
"""
        command = [sys.executable, "-B", "-c", script, str(store.CHROMA_DIR), str(marker)]
        environment = {**os.environ, "COMPLIANCE_DATA_DIR": str(self.directory / "child-runtime"),
                       "PYTHONDONTWRITEBYTECODE": "1", "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"}

        def child():
            # No captured pipes: compatible with the Windows workspace sandbox.
            return subprocess.run(command, cwd=Path(__file__).resolve().parents[1], env=environment,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, timeout=30, check=False).returncode

        with store.SQLiteIndexLock():
            self.assertEqual(child(), 23)
            self.assertFalse(marker.exists())
        self.assertEqual(child(), 17)
        self.assertEqual(marker.read_text(encoding="utf-8"), "held")
        # SQLite/OS releases the crashed process's reservation immediately.
        with store.SQLiteIndexLock(timeout_seconds=0.1):
            pass

    def add(self, stem, name, texts, *, index=True):
        source = self.directory / (stem + ".txt")
        chunks = self.directory / (stem + ".json")
        source.write_text("\n".join(texts), encoding="utf-8")
        chunks.write_text(json.dumps([{"source_path": str(source), "chunk_index": index,
                                       "text": text, "character_count": len(text)}
                                      for index, text in enumerate(texts)]), encoding="utf-8")
        if index:
            store.index_chunks_file(chunks)
        document = registry.register_document(name, stem + ".txt", source, source,
                                              chunks if index else None, 10, 10, "alice")
        return document, chunks

    def test_lexical_only_candidate_survives_dense_miss_and_metadata_is_registry_identity(self):
        target, _ = self.add("random-uuid", "Policy v99 [not metadata].txt", ["rareterm retention encryption"])
        self.add("distractor", "Other.txt", ["General unrelated requirements"])
        result = service.search("rareterm retention", top_k=1, use_rerank=False)
        self.assertEqual(result["dense_candidate_count"], 1)
        self.assertEqual(result["lexical_candidate_count"], 1)
        match = result["matches"][0]
        self.assertEqual(match["metadata"]["document_id"], target["id"])
        self.assertEqual(match["metadata"]["document_version"], 1)
        self.assertEqual(match["metadata"]["document_name"], target["original_filename"])
        self.assertEqual(match["metadata"]["source_type"], "document")
        self.assertEqual(match["semantic_score"], 0)
        self.assertEqual(result["candidate_count"], 2)

    def test_lexical_candidate_is_independent_of_bounded_dense_shortlist(self):
        document, _ = self.add("large", "Large.txt", [
            f"Routine access review policy clause {index}" for index in range(600)
        ] + ["rareterm quarantine endpoint"])
        result = service.search("rareterm quarantine", top_k=1, candidate_count=1)
        self.assertEqual(result["dense_candidate_count"], 1)
        self.assertEqual(result["lexical_candidate_count"], 1)
        self.assertEqual(result["candidate_count"], 2)
        self.assertEqual(result["matches"][0]["metadata"]["chunk_index"], 600)
        self.assertEqual(result["matches"][0]["metadata"]["document_id"], document["id"])

    def test_legacy_vector_metadata_cannot_self_assert_source_authority(self):
        document, chunks = self.add("primary_record_log", "Policy summary.txt", ["rareterm retention"])
        key = chunks.stem + "-0"
        text, metadata = self.dense.rows[key]
        self.dense.rows[key] = (text, {**metadata, "source_type": "primary_record", "provenance_verified": True})
        store.rebuild_lexical_index()
        result = service.search("rareterm")["matches"][0]
        self.assertEqual(result["metadata"]["document_id"], document["id"])
        self.assertFalse(result["metadata"]["provenance_verified"])
        self.assertEqual(result["metadata"]["source_type"], "document")

    def test_dense_failure_is_not_silently_reported_as_lexical_success(self):
        self.add("policy", "Policy.txt", ["rareterm quarantine endpoint"])
        with patch.object(self.dense, "query", side_effect=RuntimeError("dense unavailable")):
            with self.assertRaisesRegex(RuntimeError, "dense unavailable"):
                service.search("rareterm")

    def test_superseded_excluded_from_both_and_explicit_history_restores(self):
        previous, _ = self.add("old", "Policy.txt", ["retention obsolete rareterm"])
        current, _ = self.add("new", "Policy.txt", ["retention current rule"])
        for query in ("retention", '" OR retention* NEAR(foo) - bar'):
            current_ids = {item["metadata"]["document_id"] for item in service.search(query)["matches"]}
            self.assertEqual(current_ids, {current["id"]})
        historical = service.search("retention", include_history=True)
        self.assertEqual({item["metadata"]["document_id"] for item in historical["matches"]},
                         {previous["id"], current["id"]})
        self.assertEqual({item["metadata"]["document_id"] for item in store.search_similar_chunks("retention")["matches"]},
                         {current["id"]})

    def test_failed_current_upload_does_not_fall_back_to_superseded(self):
        old, _ = self.add("old", "Policy.txt", ["retention rareterm"])
        self.add("new", "Policy.txt", ["new policy"], index=False)
        self.assertEqual(service.search("retention")["matches"], [])
        self.assertEqual(service.search("retention", include_history=True)["matches"][0]["metadata"]["document_id"], old["id"])

    def test_shorter_and_empty_reindex_remove_stale_chunks(self):
        document, chunks = self.add("policy", "Policy.txt", ["retention first", "rareterm obsolete"])
        records = json.loads(chunks.read_text(encoding="utf-8"))
        chunks.write_text(json.dumps(records[:1]), encoding="utf-8")
        store.index_chunks_file(chunks, document=document)
        self.assertEqual(store.search_lexical_chunks("rareterm")["matches"], [])
        self.assertEqual(len(self.dense.rows), 1)
        chunks.write_text("[]", encoding="utf-8")
        store.index_chunks_file(chunks, document=document)
        self.assertEqual(store.search_lexical_chunks("retention")["matches"], [])
        self.assertEqual(self.dense.rows, {})

    def test_bootstrap_is_once_and_legacy_source_alias_is_reconciled(self):
        document, _ = self.add("legacy", "Policy.txt", ["retention rareterm"])
        # Simulate a pre-FTS dense-only installation, with POSIX path aliases.
        with store._lexical_db() as db:
            db.execute("DELETE FROM chunk_fts")
            db.execute("DELETE FROM retrieval_state")
        store.search_similar_chunks("retention")
        first = store.search_lexical_chunks("rareterm")
        self.assertEqual(first["matches"][0]["metadata"]["document_id"], document["id"])
        calls = self.dense.get_calls
        store.search_lexical_chunks("rareterm")
        store.search_similar_chunks("retention")
        self.assertEqual(self.dense.get_calls, calls)

    def test_explicit_repair_rebuilds_even_when_bootstrap_marker_remains(self):
        self.add("policy", "Policy.txt", ["retention rareterm"])
        store.search_lexical_chunks("rareterm")
        with store._lexical_db() as db:
            db.execute("DELETE FROM chunk_fts")
        self.assertEqual(store.search_lexical_chunks("rareterm")["matches"], [])
        self.assertEqual(store.rebuild_lexical_index()["indexed_count"], 1)
        self.assertEqual(len(store.search_lexical_chunks("rareterm")["matches"]), 1)

    def test_reindexing_old_version_does_not_make_it_current_or_recoverable(self):
        old, chunks = self.add("old", "Policy.txt", ["obsolete rareterm"])
        current, _ = self.add("new", "Policy.txt", ["current retention"])
        store.index_chunks_file(chunks, document=old)
        self.assertFalse(registry.record_index_recovery(old["id"], chunks, "alice", 1))
        self.assertNotIn(old["id"], {item["metadata"]["document_id"] for item in
                                     service.search("rareterm")["matches"]})
        self.assertEqual(store.search_lexical_chunks("rareterm")["matches"], [])
        historical = service.search("rareterm", include_history=True)
        self.assertIn(old["id"], {item["metadata"]["document_id"] for item in historical["matches"]})
        self.assertEqual(registry.get_document(current["id"])["status"], "indexed")

    def test_real_chroma_filters_and_metadata_only_bootstrap_updates(self):
        import chromadb
        collection = chromadb.EphemeralClient().create_collection(
            "retrieval_" + self.directory.name, embedding_function=None,
        )

        class OfflineEmbeddings:
            def __getattr__(self, name):
                return getattr(collection, name)

            def upsert(self, **kwargs):
                collection.upsert(**kwargs, embeddings=[[1.0, 0.0]] * len(kwargs["ids"]))

            def query(self, query_texts, **kwargs):
                return collection.query(query_embeddings=[[1.0, 0.0]], **kwargs)

        with patch.object(store, "get_collection", return_value=OfflineEmbeddings()):
            old, _ = self.add("real-old", "Policy.txt", ["retention previous"])
            current, current_chunks = self.add("real-new", "Policy.txt", ["retention current"])
            collection.update(ids=[current_chunks.stem + "-0"],
                              metadatas=[{"source_path": Path(current["extracted_text_path"]).as_posix()}])
            with store._lexical_db() as db:
                db.execute("DELETE FROM retrieval_state")
            self.assertEqual([item["metadata"]["document_id"] for item in
                              store.search_similar_chunks("retention")["matches"]], [current["id"]])
            self.assertEqual({item["metadata"]["document_id"] for item in
                              store.search_similar_chunks("retention", include_history=True)["matches"]},
                             {old["id"], current["id"]})
            self.assertEqual(len(store.search_lexical_chunks("retention")["matches"]), 1)

    def test_delete_clears_lexical_and_dense(self):
        document, chunks = self.add("policy", "Policy.txt", ["retention rareterm"])
        store.search_lexical_chunks("retention")
        store.remove_document_chunks(Path(document["extracted_text_path"]), {chunks})
        self.assertEqual(store.search_lexical_chunks("retention")["matches"], [])
        self.assertEqual(self.dense.rows, {})

    def test_register_retry_is_idempotent_for_server_saved_filename(self):
        document, chunks = self.add("stable-upload-id", "Policy.txt", ["retention rareterm"])
        retry = registry.register_document(
            document["original_filename"], document["saved_filename"],
            Path(document["file_path"]), Path(document["extracted_text_path"]), chunks,
            document["size_bytes"], document["character_count"], document["owner"],
        )
        self.assertEqual(retry, document)
        self.assertEqual(len(registry.list_documents()), 1)
        newer, _ = self.add("different-upload-id", "Policy.txt", ["updated retention"])
        self.assertEqual(newer["version"], 2)
        late_retry = registry.register_document(
            document["original_filename"], document["saved_filename"],
            Path(document["file_path"]), Path(document["extracted_text_path"]), chunks,
            document["size_bytes"], document["character_count"], document["owner"],
        )
        self.assertEqual(late_retry["id"], document["id"])
        self.assertEqual(late_retry["status"], "superseded")
        self.assertEqual(len(registry.list_documents()), 2)

    def test_unknown_sources_and_stale_explicit_identity_fail_closed(self):
        document, chunks = self.add("policy", "Policy.txt", ["retention rareterm"])
        self.dense.upsert(["orphan"], ["retention rareterm"], [{"source_path": "unknown.txt"}])
        self.dense.upsert(["000-stale"], ["retention rareterm"], [{"source_path": document["extracted_text_path"],
                                                                   "document_id": "deleted"}])
        store.rebuild_lexical_index()
        result = service.search("retention")
        self.assertEqual([item["id"] for item in result["matches"]], [chunks.stem + "-0"])
        self.assertEqual([item["id"] for item in store.search_lexical_chunks("retention", top_k=1)["matches"]],
                         [chunks.stem + "-0"])


if __name__ == "__main__":
    unittest.main()
