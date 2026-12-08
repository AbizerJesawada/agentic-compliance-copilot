"""Keep the API process alive across separate worker writes to real embedded Chroma."""
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from chromadb.api.types import EmbeddingFunction
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import documents
from app.api.access import current_user
from app.core import workspace_store
from app.services import document_jobs, document_registry, vector_store


class FixtureEmbedding(EmbeddingFunction):
    """No model downloads; real persisted Chroma index and native query path."""

    def __init__(self, model_name=None):
        pass

    def __call__(self, input):
        return [[1.0, 0.0] if 'platinumaudit' in text.lower() else [0.0, 1.0] for text in input]

    @staticmethod
    def name():
        return 'coherence-fixture'

    def get_config(self):
        return {}

    @staticmethod
    def build_from_config(config):
        return FixtureEmbedding()


class EmbeddedChromaCoherenceTests(unittest.TestCase):
    def test_warm_api_searches_queued_csv_after_separate_worker_writes(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        paths = {
            'UPLOAD_DIR': root / 'uploads',
            'EXTRACTED_TEXT_DIR': root / 'extracted_text',
            'CHUNKS_DIR': root / 'chunks',
        }
        self.enterContext(patch.multiple(documents, **paths))
        self.enterContext(patch.object(workspace_store, 'DATABASE_PATH', root / 'state.sqlite3'))
        self.enterContext(patch.object(document_registry, 'REGISTRY_FILE', root / 'legacy.json'))
        self.enterContext(patch.object(vector_store, 'CHROMA_DIR', root / 'chroma_db'))
        # Keep this test independent of any cached embedding function in the process.
        if hasattr(vector_store, '_embedding_function'):
            vector_store._embedding_function.cache_clear()
            self.addCleanup(vector_store._embedding_function.cache_clear)
        self.enterContext(patch.object(vector_store.embedding_functions, 'SentenceTransformerEmbeddingFunction', FixtureEmbedding))
        api = FastAPI()
        api.include_router(documents.router)
        api.dependency_overrides[current_user] = lambda: {'username': 'alice', 'role': 'reviewer'}
        client = self.enterContext(TestClient(api))

        initial = client.post('/documents/upload', files={'file': ('old.txt', 'Old evidence for access review.', 'text/plain')})
        self.assertEqual(initial.status_code, 200, initial.text)
        old = initial.json()
        self.assertIsNone(old['index_error'])
        response = client.post('/documents/search', json={'query': 'old evidence'})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['matches'][0]['metadata']['document_id'], old['document_id'])

        csv_input = 'Owner,Detail,Empty\r\n"Doe, Jane","platinumaudit | phase one\r\nphase two",\r\n'
        upload = client.post('/documents/upload?defer_processing=true',
                             files={'file': ('cells.csv', csv_input, 'text/csv')})
        self.assertEqual(upload.status_code, 202, upload.text)
        delete = document_jobs.create_job('alice', 'delete', {
            'document_id': old['document_id'], 'source': old['extracted_text_path'],
            'chunk_files': [old['chunks_path']], 'file_path': old['path'],
            'original_filename': old['original_filename'], 'allowed_roots': [str(root)],
        })
        worker = '''
from tests.test_chroma_worker_coherence import FixtureEmbedding
from app.document_worker import run_once
from app.services import vector_store
vector_store.embedding_functions.SentenceTransformerEmbeddingFunction = FixtureEmbedding
assert run_once() == 2
'''
        subprocess.run([sys.executable, '-B', '-c', worker], check=True, timeout=120,
                       cwd=Path(__file__).resolve().parents[1],
                       env={**os.environ, 'COMPLIANCE_DATA_DIR': str(root), 'PYTHON_DOTENV_DISABLED': '1'})
        for job_id in (delete['id'], upload.json()['job']['id']):
            job = client.get(f'/documents/jobs/{job_id}').json()
            self.assertEqual(job['status'], 'completed', job)
        self.assertIsNone(document_registry.get_document(old['document_id']))

        expected = 'CSV row: 1\nOwner: Doe, Jane\nDetail: platinumaudit | phase one\r\nphase two\nEmpty: '
        for route in ('search', 'search-hybrid'):
            with self.subTest(route=route):
                result = client.post(f'/documents/{route}', json={'query': 'platinumaudit'})
                self.assertEqual(result.status_code, 200, result.text)
                self.assertEqual([hit['text'] for hit in result.json()['matches']], [expected])
