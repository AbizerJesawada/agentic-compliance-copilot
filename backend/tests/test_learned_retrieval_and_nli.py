"""Tests for optional learned retrieval, trained NLI, and obligation graph edges."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app.core.config import settings
from app.nli import trained as trained_nli
from app.nli.types import NLIUnavailable
from app.obligations.extract import extract_obligations
from app.obligations.graph import build_edges
from app.retrieval import learned_rerank


def match(text: str, source: str = "policy.txt", chunk: int = 0) -> dict:
    return {
        "text": text,
        "metadata": {"source_path": source, "chunk_index": chunk},
    }


class LearnedRerankFeatureTests(unittest.TestCase):
    def test_feature_matrix_has_expected_shape(self):
        rows = learned_rerank._features(
            "The controller must notify within 72 hours.",
            [
                match("The controller must notify the authority within 72 hours."),
                match("The processor may retain data for seven years.", chunk=1),
                match("Notification must be encrypted.", source="other.txt"),
            ],
        )
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(len(row) == 18 for row in rows))
        self.assertTrue(all(isinstance(value, float) for row in rows for value in row))

    def test_features_are_deterministic(self):
        matches = [
            match("The controller must notify the authority within 72 hours."),
            match("The processor may retain data for seven years.", chunk=1),
        ]
        first = learned_rerank._features("notify within 72 hours", matches)
        second = learned_rerank._features("notify within 72 hours", matches)
        self.assertEqual(first, second)

    def test_missing_model_is_a_graceful_noop(self):
        matches = [
            match("first passage about breach notification"),
            match("second passage about retention", chunk=1),
        ]
        with patch.object(
            learned_rerank,
            "settings",
            SimpleNamespace(learned_rerank_model=settings.data_dir / "missing.joblib"),
        ), \
                patch.object(learned_rerank, "_bundle", None), \
                patch.object(learned_rerank, "_unavailable", False):
            result = learned_rerank.rerank("breach notification", matches)
        self.assertEqual([item["text"] for item in result], [item["text"] for item in matches])
        self.assertTrue(all("learned_score" not in item for item in result))

    def test_empty_input_returns_empty(self):
        self.assertEqual(learned_rerank.rerank("anything", []), [])


class LearnedRerankArtifactTests(unittest.TestCase):
    def setUp(self):
        if not settings.learned_rerank_model.exists():
            self.skipTest("Trained reranker artifact is not present.")

    def test_artifact_produces_ordered_scores(self):
        with patch.object(learned_rerank, "_bundle", None), \
                patch.object(learned_rerank, "_unavailable", False):
            result = learned_rerank.rerank(
                "The controller must notify the supervisory authority within 72 hours.",
                [
                    match("The processor may retain personal data for seven years.", chunk=1),
                    match("The controller must notify the supervisory authority within 72 hours."),
                    match("Employees must complete security training annually.", chunk=2),
                ],
            )
        self.assertEqual(len(result), 3)
        scores = [item["learned_score"] for item in result]
        self.assertEqual(scores, sorted(scores, reverse=True))
        self.assertEqual(result[0]["text"], "The controller must notify the supervisory authority within 72 hours.")


class TrainedNLITests(unittest.TestCase):
    def setUp(self):
        if not settings.nli_trained_model.exists():
            self.skipTest("Trained NLI artifact is not present.")

    def test_classifies_supporting_and_contradicting_claims(self):
        with patch.object(trained_nli, "_bundle", None):
            predictions = trained_nli.classify_pairs([
                (
                    "The Controller shall notify the supervisory authority within 72 hours.",
                    "The Controller must notify the supervisory authority within 72 hours.",
                ),
                (
                    "The Controller shall notify the supervisory authority within 72 hours.",
                    "The Controller has no obligation to notify anyone.",
                ),
            ])
        self.assertEqual(len(predictions), 2)
        for prediction in predictions:
            self.assertIn(prediction.label, {"Entailment", "Contradiction", "NotMentioned"})
            total = prediction.contradiction + prediction.entailment + prediction.neutral
            self.assertAlmostEqual(total, 1.0, places=3)

    def test_missing_artifact_raises_clear_error(self):
        with patch.object(
            trained_nli,
            "settings",
            SimpleNamespace(nli_trained_model=settings.data_dir / "missing.joblib"),
        ), \
                patch.object(trained_nli, "_bundle", None):
            with self.assertRaises(NLIUnavailable):
                trained_nli.classify_pairs([("a premise", "a hypothesis")])


class ObligationGraphTests(unittest.TestCase):
    TEXT = (
        "The Controller must notify the supervisory authority within 72 hours of a breach.\n"
        "Notification to the supervisory authority is not required if the breach is low risk.\n"
        "The Controller must notify data subjects without undue delay unless the data is encrypted.\n"
        "The Legal Team must review the notification before it is sent.\n"
        "The Records Manager must delete personal data within 60 days after a retention period expires.\n"
        "The Records Manager must obtain approval before destroying records subject to a legal hold.\n"
    )

    def setUp(self):
        document = {"id": "graph", "name": "graph.txt", "text": self.TEXT}
        self.obligations = extract_obligations(document)
        self.edges = build_edges(self.obligations, [document])

    def test_internal_exception_becomes_self_edge(self):
        exceptions = [edge for edge in self.edges if edge["kind"] == "exception"]
        self.assertTrue(exceptions)
        self.assertTrue(any(
            edge["source_quote"] == edge["target_quote"] and "unless" in edge["source_quote"]
            for edge in exceptions
        ))

    def test_external_carve_out_attaches_to_governing_obligation(self):
        exceptions = [
            edge for edge in self.edges
            if edge["kind"] == "exception" and edge["source_quote"] != edge["target_quote"]
        ]
        self.assertEqual(len(exceptions), 1)
        self.assertIn("notify the supervisory authority", exceptions[0]["source_quote"])
        self.assertIn("not required", exceptions[0]["target_quote"])

    def test_prerequisite_resolves_to_delete_obligation(self):
        dependencies = [edge for edge in self.edges if edge["kind"] == "dependency"]
        self.assertTrue(dependencies)
        delete = next(
            obligation for obligation in self.obligations
            if obligation.action == "delete"
        )
        self.assertTrue(any(edge["target_id"] == delete.id for edge in dependencies))

    def test_edges_have_provenance_and_confidence(self):
        self.assertTrue(self.edges)
        for edge in self.edges:
            self.assertTrue(edge["source_quote"])
            self.assertTrue(edge["target_quote"])
            self.assertGreater(edge["confidence"], 0)
            self.assertLessEqual(edge["confidence"], 1)
            self.assertTrue(edge["rationale"])


if __name__ == "__main__":
    unittest.main()
