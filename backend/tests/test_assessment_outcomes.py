"""Exercise the wire contract, persisted conversation, and both report formats offline."""
import csv
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import fitz
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.runnables import RunnableLambda

from app.api import assistant, documents
from app.api.access import current_user
from app.core import workspace_store
from app.services import control_discovery, document_compare, risk_graph
from app.services.risk_reports import save_risk_report


class AssessmentOutcomes(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(workspace_store, 'DATABASE_PATH', self.directory / 'state.sqlite3'))
        api = FastAPI()
        api.include_router(assistant.router)
        api.include_router(documents.router)
        api.dependency_overrides[current_user] = lambda: {'username': 'assessment-tests', 'role': 'analyst'}
        self.client = self.enterContext(TestClient(api))

    def post(self, route, **payload):
        response = self.client.post('/documents/' + route, json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def chat(self, query, session):
        result = self.post('assistant/query', query=query, session_id=session)['result']
        stored = self.client.get('/documents/assistant/sessions/' + session).json()['messages'][-1]
        self.assertEqual(stored['content'], result['assessment_message'])
        return result

    def test_risk_unknown_zero_and_summary_failure_survive_export(self):
        for session, text, expected, score in [
            ('empty', None, 'insufficient_evidence', None),
            ('examined', 'Unrelated text.', 'completed', 0),
            ('offline', 'Confidentiality.', 'provider_error', 1),
        ]:
            matches = [] if text is None else [{'text': text}]
            with (patch.object(risk_graph, 'hybrid_search', return_value={'matches': matches}),
                  patch.object(risk_graph, 'generate_risk_summary', side_effect=RuntimeError) as summary):
                result = self.chat('assess risk', session)
            self.assertEqual((result['assessment_status'], result['risk_score']), (expected, score))
            self.assertEqual(summary.called, session == 'offline')
            if text is None:
                self.assertIsNone(result['risk_level'])
        save_risk_report({'query': 'legacy', 'retrieved_chunk_count': 0, 'risk_score': 0, 'risk_level': 'low'}, 'assessment-tests')
        export = '/documents/export/risk-report?format='
        rows = list(csv.DictReader(io.StringIO(self.client.get(export + 'csv').text)))
        self.assertEqual([row['Assessment Status'] for row in rows], ['insufficient_evidence', 'completed', 'provider_error', 'insufficient_evidence'])
        self.assertEqual([row['Risk Score'] for row in rows], ['', '0', '1', ''])
        with fitz.open(stream=self.client.get(export + 'pdf').content, filetype='pdf') as pdf:
            text = '\n'.join(page.get_text() for page in pdf)
        for phrase in ['insufficient_evidence', 'Risk Score: Not assessed', 'Risk Score: 0', 'provider_error']:
            self.assertIn(phrase, text)

    def test_discovery_distinguishes_all_empty_outcomes_in_history(self):
        proposed = {'control_name': 'Audit', 'evidence': 'Invented.', 'recommendation': 'Review.'}
        for session, matches, raw, status in [
            ('empty', [], [], 'insufficient_evidence'),
            ('zero', [{'text': 'Scope.'}], [], 'completed'),
            ('rejected', [{'text': 'Scope.'}], [proposed], 'rejected_evidence'),
            ('failed', [{'text': 'Scope.'}], None, 'provider_error'),
        ]:
            with (patch.object(control_discovery, 'search_similar_chunks', return_value={'matches': matches}),
                  patch.object(control_discovery, 'get_llm', side_effect=RuntimeError if raw is None else None,
                               return_value=RunnableLambda(lambda _: json.dumps(raw))) as model):
                result = self.chat('find additional controls', session)
            self.assertEqual(result['assessment_status'], status)
            self.assertEqual(result['rejected_count'], int(session == 'rejected'))
            self.assertEqual(result['saved_pending_controls'], [])
            self.assertEqual(model.called, bool(matches))

    def test_comparison_distinguishes_zero_rejected_and_provider_failure(self):
        file = self.directory / 'policy.txt'
        file.write_text('Review quarterly.', encoding='utf-8')
        self.enterContext(patch.object(documents, 'get_document', return_value={
            'original_filename': 'policy', 'extracted_text_path': str(file),
        }))
        self.enterContext(patch.object(documents, 'log_action'))
        payload = {'document_a_id': 'a', 'document_b_id': 'b'}
        candidate = {'topic': 'review', 'document_a_excerpt': 'Invented.',
                     'document_b_excerpt': 'Review quarterly.', 'explanation': 'Conflict.'}
        for raw, status in [([], 'completed'), ([candidate], 'rejected_evidence')]:
            with patch.object(document_compare, 'get_llm', return_value=RunnableLambda(lambda _: json.dumps(raw))):
                result = self.post('compare', **payload)
            self.assertEqual((result['assessment_status'], result['conflicts'], result['rejected_count']),
                             (status, [], len(raw)))
        with patch.object(document_compare, 'get_llm', side_effect=RuntimeError):
            self.assertEqual(self.client.post('/documents/compare', json=payload).status_code, 502)
        file.write_text(' ', encoding='utf-8')
        with patch.object(document_compare, 'get_llm') as model:
            self.assertEqual(self.post('compare', **payload)['assessment_status'], 'insufficient_evidence')
            model.assert_not_called()
