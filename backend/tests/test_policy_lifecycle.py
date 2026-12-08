"""Version-chain and multi-process comparison-index regression tests."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from llama_index.core.embeddings import MockEmbedding

from app.api import documents
from app.api.access import current_user
from app.core import workspace_store
from app.services import document_jobs, document_registry as registry, llamaindex_retriever as comparison, vector_store


class PolicyLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(workspace_store, 'DATABASE_PATH', self.root / 'state.sqlite3'))
        self.enterContext(patch.object(registry, 'REGISTRY_FILE', self.root / 'legacy.json'))
        self.enterContext(patch.object(vector_store, 'CHROMA_DIR', self.root / 'test-index'))
        self.dense = self.enterContext(patch.object(vector_store, 'get_collection'))
        self.dense.return_value.get.return_value = {'ids': [], 'documents': [], 'metadatas': []}

    def register(self, version, name='policy.txt'):
        source = self.root / f'{name}-{version}.txt'
        chunks = source.with_suffix('.json')
        text = f'Policy revision {version} requires an independent review.'
        source.write_text(text, encoding='utf-8')
        chunks.write_text(json.dumps([{'text': text, 'source_path': str(source), 'chunk_index': 0,
                                       'character_count': len(text)}]), encoding='utf-8')
        return registry.register_document(name, source.name, source, source, chunks, len(text), len(text), 'alice')

    def test_delete_each_position(self):
        for size, position, expected in [(3, 1, [3]), (3, 0, [3]), (3, 2, [2]), (1, 0, [])]:
            with self.subTest(size=size, position=position):
                name = f'{size}-{position}.txt'
                versions = [self.register(i + 1, name) for i in range(size)]
                for version in versions:
                    vector_store.index_chunks_file(Path(version['chunks_path']))
                self.assertTrue(registry.delete_document(versions[position]['id']))
                hits = vector_store.search_lexical_chunks('independent review', top_k=30)['matches']
                family = {v['id'] for v in versions}
                self.assertEqual([h['metadata']['document_id'] for h in hits if h['metadata']['document_id'] in family],
                                 [versions[i - 1]['id'] for i in expected])
                self.assertEqual([r['version'] for r in registry.retrieval_documents() if r['original_filename'] == name], expected)
                survivors = versions[:position] + versions[position + 1:]
                for i, row in enumerate(survivors):
                    successor = survivors[i + 1]['id'] if i + 1 < len(survivors) else None
                    self.assertEqual(registry.get_document(row['id'])['superseded_by'], successor)

    def test_in_progress_delete_is_not_resurrected_by_upload_or_rollback(self):
        first = self.register(1)
        with workspace_store.transaction() as db:
            db.execute("UPDATE documents SET status='deleting' WHERE id=?", (first['id'],))
        second = self.register(2)
        self.assertEqual(registry.get_document(first['id'])['status'], 'deleting')
        self.assertEqual([r['id'] for r in registry.retrieval_documents(include_history=True)], [second['id']])
        self.assertTrue(registry.delete_document(second['id']))
        self.assertEqual(registry.get_document(first['id'])['status'], 'deleting')
        self.assertEqual(registry.retrieval_documents(), [])

    def test_cached_index_after_separate_worker_deletes_document(self):
        doc = self.register(1)
        chunks = Path(doc['chunks_path'])
        api = FastAPI()
        api.include_router(documents.router)
        api.dependency_overrides[current_user] = lambda: {'username': 'alice', 'role': 'reviewer'}
        client = self.enterContext(TestClient(api))
        self.enterContext(patch.object(documents, 'CHUNKS_DIR', self.root))

        def search():
            response = client.post('/documents/llamaindex/search', json={'query': 'review'})
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()['matches']
        with (patch.object(comparison, 'get_embedding_model', return_value=MockEmbedding(embed_dim=8)),
              patch.object(comparison, 'llamaindex_index', None), patch.object(comparison, 'indexed_sources', {}),
              patch.object(comparison, 'indexed_chunks_path', None)):
            response = client.post('/documents/llamaindex/index', json={'chunks_path': str(chunks)})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertIn('Policy revision 1', search()[0]['text'])
            job = document_jobs.create_job('alice', 'delete', {
                'document_id': doc['id'], 'source': doc['extracted_text_path'], 'chunk_files': [str(chunks)],
                'file_path': doc['file_path'], 'original_filename': doc['original_filename'],
                'allowed_roots': [str(self.root)],
            })
            worker = '''
import sys
from pathlib import Path
from unittest.mock import Mock
from app.document_worker import run_once
from app.services import vector_store
vector_store.CHROMA_DIR = Path(sys.argv[1])
vector_store.get_collection = Mock()
vector_store.get_collection.return_value.get.return_value = {'ids': [], 'documents': [], 'metadatas': []}
assert run_once() == 1
'''
            subprocess.run([sys.executable, '-B', '-c', worker, str(vector_store.CHROMA_DIR)],
                           cwd=Path(__file__).resolve().parents[1], timeout=120, check=True,
                           env={**os.environ, 'COMPLIANCE_DATA_DIR': str(self.root), 'HF_HUB_OFFLINE': '1'})
            self.assertEqual(document_jobs.get_job(job['id'])['status'], 'completed')
            self.assertFalse(chunks.exists())
            self.assertIsNotNone(comparison.llamaindex_index)  # Distinct process: still in memory.
            self.assertEqual(search(), [])
