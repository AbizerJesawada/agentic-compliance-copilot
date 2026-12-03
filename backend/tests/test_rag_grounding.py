"""End-to-end tests for the RAG graph's citation enforcement."""

import unittest
from contextlib import ExitStack
from unittest.mock import patch

from app.services import rag_graph
from app.services.answer_grounding import ABSTENTION

POLICY = (
    "The controller must notify the supervisory authority within 72 hours of a "
    "personal data breach."
)


def matches(distance: float = 0.1, text: str = POLICY) -> list[dict]:
    return [{
        "id": "chunk-1",
        "text": text,
        "distance": distance,
        "metadata": {"source_path": "policy.txt", "chunk_index": 0},
    }]


def run(answer=None, error=None, distance=0.1, text=POLICY) -> dict:
    with ExitStack() as stack:
        stack.enter_context(patch.object(
            rag_graph, "hybrid_search", return_value={"matches": matches(distance, text)},
        ))
        if error is not None:
            stack.enter_context(patch.object(
                rag_graph, "generate_langchain_answer", side_effect=error,
            ))
        else:
            stack.enter_context(patch.object(
                rag_graph, "generate_langchain_answer",
                return_value=(answer, {"total_tokens": 12}),
            ))
        return rag_graph.run_rag_graph("How quickly must a breach be reported?", top_k=3)


class GroundedAnswerGraphTests(unittest.TestCase):
    def test_cited_generative_answer_is_accepted(self):
        result = run("Breaches must be notified within 72 hours [1].")
        self.assertEqual(result["answer_type"], "generative")
        self.assertEqual(result["grounding"]["citations"], [1])
        self.assertFalse(result["grounding"]["should_abstain"])
        self.assertEqual(result["token_usage"], {"total_tokens": 12})

    def test_uncited_generative_answer_falls_back_to_extractive(self):
        result = run("Breaches must be notified within 72 hours.")
        self.assertEqual(result["answer_type"], "extractive_fallback")
        self.assertEqual(result["confidence"], "medium")
        self.assertIn("Generated answer failed citation grounding", result["llm_error"])
        self.assertIn("72 hours", result["answer"])

    def test_invalid_citation_falls_back(self):
        result = run("Breaches must be notified within 72 hours [9].")
        self.assertEqual(result["answer_type"], "extractive_fallback")

    def test_llm_failure_uses_verified_extractive_answer(self):
        result = run(error=RuntimeError("provider down"))
        self.assertEqual(result["answer_type"], "extractive")
        self.assertEqual(result["llm_error"], "Grounded answer generation failed.")
        self.assertFalse(result["grounding"]["should_abstain"])

    def test_low_similarity_abstains_without_calling_the_model(self):
        with patch.object(
            rag_graph, "generate_langchain_answer",
        ) as generate:
            result = run("anything", distance=0.95)
        generate.assert_not_called()
        self.assertEqual(result["answer"], ABSTENTION)
        self.assertEqual(result["sources"], [])
        self.assertEqual(result["confidence"], "low")
        self.assertFalse(result["execution"]["generation_attempted"])

    def test_unsafe_model_input_abstains(self):
        from app.core.model_limits import UnsafeModelInput

        result = run(error=UnsafeModelInput("blocked"))
        self.assertEqual(result["answer_type"], "abstained")
        self.assertIn("safely", result["answer"])


class ExtractiveAnswerTests(unittest.TestCase):
    """The extractive path must satisfy the same citation contract as the LLM."""

    def match(self, text: str) -> dict:
        return {
            "id": "chunk-1",
            "text": text,
            "distance": 0.2,
            "metadata": {"source_path": "addendum.txt", "chunk_index": 0},
        }

    def test_heading_is_stripped_and_each_sentence_is_cited(self):
        from app.services.answer_grounding import verify_answer
        from app.services.rag_answer import generate_grounded_answer

        text = (
            "Vendor Addendum\n\n"
            "The Controller shall notify the authority within 24 hours. "
            "The vendor may retain personal data for seven years."
        )
        result = generate_grounded_answer("How quickly is a breach notified?", [self.match(text)])

        self.assertNotIn("Vendor Addendum", result["answer"])
        self.assertEqual(result["answer"].count("[1]"), 2)

        report = verify_answer(result["answer"], result["sources"])
        self.assertFalse(report.should_abstain)
        self.assertEqual(report.unsupported_sentences, [])
        self.assertEqual(report.citations, [1])

    def test_multi_sentence_extractive_answer_survives_the_graph(self):
        text = (
            "Vendor Addendum\n\n"
            "The Controller shall notify the authority within 24 hours. "
            "The vendor may retain personal data for seven years."
        )
        result = run(error=RuntimeError("provider down"), text=text)
        self.assertEqual(result["answer_type"], "extractive")
        self.assertFalse(result["grounding"]["should_abstain"])
        self.assertEqual(result["grounding"]["unsupported_sentences"], [])
        self.assertEqual(result["grounding"]["citations"], [1])
        self.assertNotIn("Based on the retrieved document context", result["answer"])
        self.assertEqual(result["answer"].count("[1]"), 2)


class EvaluationReportListingTests(unittest.TestCase):
    """Foreign JSON files in the reports directory must not break listing."""

    def test_skips_benchmarks_and_corrupt_files(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        from app.services import rag_evaluator

        with TemporaryDirectory() as folder:
            directory = Path(folder)
            (directory / "rag_evaluation_ok.json").write_text(json.dumps({
                "report_id": "abc", "created_at": "2026-11-26", "total_cases": 2,
                "passed_cases": 2, "failed_cases": 0, "pass_rate": 1.0,
            }), encoding="utf-8")
            (directory / "contract-nli-cycle.json").write_text(json.dumps({
                "benchmark": "ContractNLI", "methods": {},
            }), encoding="utf-8")
            (directory / "broken.json").write_text("{not json", encoding="utf-8")

            with patch.object(rag_evaluator, "EVALUATION_REPORTS_DIR", directory):
                reports = rag_evaluator.list_evaluation_reports(limit=10)

        self.assertEqual([report["report_id"] for report in reports], ["abc"])

    def test_default_reports_directory_is_under_data_dir(self):
        """Runtime reports must not be written into the source tree."""
        from pathlib import Path
        from unittest.mock import patch

        from app.core.config import settings
        from app.services import rag_evaluator

        with patch.object(rag_evaluator, "EVALUATION_REPORTS_DIR", None):
            resolved = rag_evaluator._reports_dir()

        self.assertEqual(resolved, Path(settings.data_dir) / "evaluation_reports")
        self.assertEqual(resolved.parent, Path(settings.data_dir))


if __name__ == "__main__":
    unittest.main()
