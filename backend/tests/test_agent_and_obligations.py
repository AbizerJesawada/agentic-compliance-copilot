import json
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.agent.models import ToolCall
from app.agent.runtime import EvidenceAgent, coverage, plan, single_shot
from app.agent.tools import Tool, ToolRegistry, verify_claim
from app.core import migrations, workspace_store
from app.main import app
from app.obligations.conflicts import detect_conflicts
from app.obligations.evidence_tests import compile_evidence_tests
from app.obligations.extract import extract_obligations
from app.retrieval.service import (
    bm25_scores,
    fuse_matches,
    inverse_document_frequency,
    reciprocal_rank_fusion,
    weighted_lexical_score,
)
from app.services.answer_grounding import verify_answer
from app.services import auth, audit_trail

POLICY = (
    "The Controller shall notify the supervisory authority within 72 hours of a breach.\n"
    "The vendor must not retain personal data after termination.\n"
    "All employees must complete security training annually.\n"
    "The processor may appoint a sub-processor only with prior written consent."
)
OTHER = (
    "The Controller shall notify the supervisory authority within 24 hours of a breach.\n"
    "The vendor may retain personal data for seven years after termination."
)


def document(identifier: str, text: str) -> dict:
    return {"id": identifier, "name": identifier + ".txt", "text": text}


class ObligationExtractionTests(unittest.TestCase):
    def setUp(self):
        self.obligations = extract_obligations(document("policy", POLICY))

    def test_extracts_actor_action_and_deadline(self):
        first = self.obligations[0]
        self.assertEqual(first.action, "notify")
        self.assertEqual(first.actor, "Controller")
        self.assertIn("supervisory authority", first.object)
        self.assertEqual(first.deadline_hours, 72.0)
        self.assertEqual(first.modality, "mandatory")
        self.assertFalse(first.needs_review)

    def test_detects_prohibition_and_permission(self):
        modalities = {obligation.modality for obligation in self.obligations}
        self.assertIn("prohibited", modalities)
        self.assertIn("permissive", modalities)

    def test_evidence_tests_are_compiled_for_every_obligation(self):
        tests = compile_evidence_tests(self.obligations)
        self.assertEqual(len(tests), len(self.obligations))
        self.assertTrue(all(test["procedure"] for test in tests))
        self.assertTrue(all(test["acceptance_criteria"] for test in tests))
        self.assertTrue(any(test["priority"] == "high" for test in tests))

    def test_detects_deadline_and_modality_conflicts(self):
        conflicts = detect_conflicts(
            extract_obligations(document("policy", POLICY))
            + extract_obligations(document("other", OTHER)),
            use_nli=False,
        )
        kinds = {conflict.kind for conflict in conflicts}
        self.assertIn("deadline", kinds)
        self.assertIn("modality", kinds)
        deadline = next(conflict for conflict in conflicts if conflict.kind == "deadline")
        self.assertEqual(deadline.severity, "high")
        self.assertGreaterEqual(deadline.confidence, 0.8)

    def test_ignores_sentences_without_deontic_cues(self):
        obligations = extract_obligations(document("plain", "This document describes the weather."))
        self.assertEqual(obligations, [])

    def test_prohibition_and_permission_about_different_recipients_do_not_conflict(self):
        text = (
            "The Permit Officer may disclose applicant contact details to the emergency "
            "services where there is an immediate risk.\n"
            "The Permit Officer must not disclose applicant contact details to commercial "
            "mailing lists."
        )
        conflicts = detect_conflicts(extract_obligations(document("permits", text)), use_nli=False)
        self.assertEqual(
            [conflict for conflict in conflicts if conflict.kind == "modality"], [],
        )

    def test_prohibition_and_narrower_permission_about_same_object_conflict(self):
        text = (
            "The Procurement Team must not grant supplier portal access to external auditors.\n"
            "The Procurement Team may grant supplier portal access to external auditors "
            "where required by law."
        )
        conflicts = detect_conflicts(extract_obligations(document("vendors", text)), use_nli=False)
        self.assertIn("modality", {conflict.kind for conflict in conflicts})

    def test_unless_clause_emits_an_exception_not_a_duplicate_condition(self):
        from app.obligations.service import build_obligation_graph

        text = (
            "The Quality Lead must destroy temperature logs within 1 year of closure "
            "unless a product recall is open."
        )
        report = build_obligation_graph([document("coldchain", text)])
        kinds = [edge["kind"] for edge in report["edges"]]
        self.assertIn("exception", kinds)
        self.assertNotIn("condition", kinds)


class GroundingTests(unittest.TestCase):
    def test_valid_citation_passes(self):
        report = verify_answer(
            "Breaches must be reported within 72 hours [1].",
            [{"text": "Report any data breach within 72 hours."}],
        )
        self.assertFalse(report.should_abstain)
        self.assertEqual(report.citations, [1])

    def test_missing_citation_is_unsupported(self):
        report = verify_answer(
            "Breaches must be reported within 72 hours.",
            [{"text": "Report any data breach within 72 hours."}],
        )
        self.assertTrue(report.should_abstain)
        self.assertEqual(len(report.unsupported_sentences), 1)

    def test_invalid_citation_is_flagged(self):
        report = verify_answer(
            "Breaches must be reported within 72 hours [3].",
            [{"text": "Report any data breach within 72 hours."}],
        )
        self.assertTrue(report.should_abstain)
        self.assertEqual(report.invalid_citations, [3])

    def test_abstention_text_is_not_penalised(self):
        report = verify_answer(
            "I could not find relevant information in the indexed documents.", [],
        )
        self.assertTrue(report.should_abstain)


class RetrievalTests(unittest.TestCase):
    def test_bm25_prefers_rare_term_match(self):
        scores = bm25_scores("breach notification", [
            "The policy covers breach notification duties.",
            "The policy covers office supplies.",
            "A different rule mentions notification.",
        ])
        self.assertEqual(max(range(3), key=lambda index: scores[index]), 0)

    def test_weighted_lexical_rewards_rare_terms(self):
        documents = ["breach notification duty", "general policy text", "policy text"]
        idf = inverse_document_frequency(documents)
        self.assertGreater(
            weighted_lexical_score("breach", documents[0], idf),
            weighted_lexical_score("policy", documents[0], idf),
        )

    def test_rrf_fuses_rankings(self):
        fused = reciprocal_rank_fusion([[0, 1], [1, 0]])
        self.assertAlmostEqual(fused[0], fused[1])

    def test_fusion_deduplicates_and_explains(self):
        matches = [
            {"id": "a", "text": "breach notification within 72 hours", "distance": 0.1},
            {"id": "b", "text": "breach notification within 72 hours", "distance": 0.2},
            {"id": "c", "text": "office supplies", "distance": 0.6},
        ]
        fused = fuse_matches("breach notification", matches, top_k=5)
        self.assertEqual(len(fused), 2)
        self.assertIn("BM25", fused[0]["retrieval_reason"])


class FakeTools:
    """Deterministic tool registry that exercises every branch of the policy."""

    def __init__(self, empty_first=False, contradict=False):
        self.empty_first = empty_first
        self.contradict = contradict
        self.calls = []
        self.search_count = 0

    def registry(self):
        return ToolRegistry([
            Tool("search", "fake search", self.search),
            Tool("verify", "fake verify", self.verify),
        ])

    def search(self, query, top_k=6):
        self.calls.append(("search", query))
        self.search_count += 1
        if self.empty_first and self.search_count == 1:
            return {"matches": []}
        if "exception" in query:
            return {"matches": [{
                "id": "x", "text": "The obligation does not apply to archived backups.",
                "metadata": {"source_path": "exception.txt"}, "distance": 0.2,
            }]}
        return {"matches": [{
            "id": "a",
            "text": "The controller must notify the authority within 72 hours of a breach.",
            "metadata": {"source_path": "policy.txt"}, "distance": 0.1,
        }]}

    def verify(self, claim, passage):
        self.calls.append(("verify", claim))
        return {
            "method": "nli", "relation": "contradicts" if self.contradict else "supports",
            "support": 0.2 if self.contradict else 0.9,
            "contradiction": 0.9 if self.contradict else 0.0, "confidence": 0.9,
        }


class AgentRuntimeTests(unittest.TestCase):
    def test_plan_decomposes_compliance_sub_questions(self):
        steps = plan("What must the controller do after a breach?")
        self.assertEqual(len(steps), 4)
        self.assertTrue(any("exception" in step for step in steps[1:]))

    def test_agent_searches_verifies_and_terminates(self):
        fake = FakeTools()
        result = EvidenceAgent(fake.registry()).run(
            "The controller must notify the authority within 72 hours of a breach."
        )
        tools = [step["tool"] for step in result["trace"]]
        self.assertEqual(tools[0], "search")
        self.assertIn("verify", tools)
        self.assertIn(result["termination"], {"evidence sufficient", "max_steps_reached"})
        self.assertEqual(result["verdict"], "supported")
        self.assertFalse(result["requires_review"])

    def test_agent_reformulates_after_empty_results(self):
        fake = FakeTools(empty_first=True)
        result = EvidenceAgent(fake.registry()).run(
            "The controller must notify the authority within 72 hours of a breach."
        )
        self.assertGreaterEqual(len(result["trace"]), 2)
        self.assertTrue(result["evidence"])

    def test_contradiction_escalates_to_human(self):
        fake = FakeTools(contradict=True)
        result = EvidenceAgent(fake.registry()).run(
            "The controller must notify the authority within 72 hours of a breach."
        )
        self.assertTrue(result["requires_review"])
        self.assertIn(result["verdict"], {"contradicted", "needs_review"})
        self.assertTrue(any("exception" in str(step["arguments"]) for step in result["trace"]))

    def test_budget_and_step_limits_are_respected(self):
        fake = FakeTools(empty_first=True)
        result = EvidenceAgent(fake.registry()).run("breach notification", max_steps=1)
        self.assertEqual(result["steps"], 1)
        self.assertIn(result["termination"], {"max_steps_reached", "budget_exhausted"})

    def test_single_shot_reports_metrics(self):
        result = single_shot("breach notification")
        self.assertIn("verdict", result)
        self.assertIn("sufficiency", result)

    def test_coverage_uses_content_terms(self):
        self.assertEqual(coverage("breach notification", ["breach notification duty"]), 1.0)
        self.assertEqual(coverage("breach notification", ["unrelated text"]), 0.0)

    def test_coverage_does_not_match_substrings(self):
        self.assertEqual(coverage("fine", ["defined terms"]), 0.0)
        self.assertEqual(coverage("data breach", ["metadata breach"]), 0.5)

    def test_numeric_contradiction_applies_to_questions(self):
        from app.services.answer_grounding import lexical_contradiction
        self.assertGreaterEqual(
            lexical_contradiction(
                "Were terminated accounts disabled within 24 hours?",
                "The terminated account K-7 was not disabled for 52 hours.",
            ),
            0.6,
        )
        self.assertEqual(
            lexical_contradiction(
                "Is notification required for a low-risk breach?",
                "Notification is not required for a low-risk breach.",
            ),
            0.0,
        )

    def test_primary_record_outranks_summary_report(self):
        documents = [
            ("policy.txt", "The IT Administrator must revoke access within 24 hours after termination."),
            ("offboarding-export.txt", "The export shows all terminated accounts were disabled within 24 hours."),
            ("offboarding-exception.txt", "The terminated account K-7 was not disabled for 52 hours."),
        ]

        def search(query: str, top_k: int = 6) -> dict:
            return {
                "query": query,
                "matches": [
                    {
                        "text": text,
                        "metadata": {"source_path": name, "provenance_verified": True,
                                     "source_type": "primary_record" if "exception" in name else "summary" if "export" in name else "policy"},
                        "score": 1.0,
                    }
                    for name, text in documents
                ][:top_k],
            }

        registry = ToolRegistry([
            Tool("search", "test search", search),
            Tool("verify", "test verify", verify_claim),
        ])
        goal = "Were terminated accounts revoked within 24 hours?"
        agent_result = EvidenceAgent(registry).run(goal, top_k=3)
        baseline = single_shot(goal, top_k=3, tools=registry)
        self.assertEqual(agent_result["verdict"], "contradicted")
        self.assertTrue(agent_result["sufficiency"]["primary_contradiction"])
        self.assertTrue(agent_result["sufficiency"]["summary_only_support"])
        self.assertEqual(baseline["verdict"], "needs_review")


class MigrationTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.db_path = self.folder / "state.sqlite3"
        self.enterContext(patch.object(workspace_store, "DATABASE_PATH", self.db_path))

    def test_migrations_are_idempotent_and_create_tables(self):
        with workspace_store.transaction() as db:
            first = migrations.apply_migrations(db)
            second = migrations.apply_migrations(db)
            tables = {
                row[0] for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
        self.assertTrue(first)
        self.assertEqual(second, [])
        self.assertTrue({
            "documents", "control_reviews", "conversation_messages",
            "answer_feedback", "agent_runs", "audit_events",
        }.issubset(tables))

    def test_legacy_import_runs_once(self):
        legacy = self.folder / "documents.json"
        legacy.write_text(json.dumps([{
            "id": "doc-1", "owner": "alice", "original_filename": "policy.txt",
            "file_path": "upload.txt", "extracted_text_path": "text.txt",
        }]), encoding="utf-8")
        from app.services import document_registry
        with patch.object(document_registry, "REGISTRY_FILE", legacy):
            self.assertEqual(len(document_registry.list_documents()), 1)
            self.assertTrue(document_registry.delete_document("doc-1"))
            self.assertEqual(document_registry.list_documents(), [])


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(workspace_store, "DATABASE_PATH", self.folder / "state.sqlite3"))
        self.enterContext(patch.object(auth, "USERS_FILE", self.folder / "users.json"))
        self.enterContext(patch.object(audit_trail, "AUDIT_FILE", self.folder / "legacy-audit.json"))
        auth.save_users([
            {"username": username, "role": role}
            for username, role in (("alice", "analyst"), ("robin", "reviewer"))
        ])
        self.records = []
        for identifier, text in (("policy", POLICY), ("other", OTHER)):
            path = self.folder / f"{identifier}.txt"
            path.write_text(text, encoding="utf-8")
            self.records.append({
                "id": identifier, "original_filename": path.name,
                "extracted_text_path": str(path), "owner": "alice",
            })
        self.enterContext(patch("app.api.obligations.list_documents", return_value=self.records))
        self.client = self.enterContext(TestClient(app))

    def headers(self, name="alice", role="analyst"):
        return {"Authorization": "Bearer " + auth.create_token(name, role)}

    def test_obligations_flow(self):
        created = self.client.post(
            "/obligations/analyze",
            headers=self.headers(),
            json={"document_ids": ["policy", "other"], "use_nli": False},
        )
        self.assertEqual(created.status_code, 201, created.text)
        payload = created.json()
        self.assertGreater(payload["analysis"]["summary"]["obligation_count"], 0)
        self.assertGreater(payload["analysis"]["summary"]["conflict_count"], 0)

        report_id = payload["id"]
        self.assertEqual(
            self.client.post(
                f"/obligations/{report_id}/review",
                headers=self.headers(),
                json={"decision": "accepted", "note": "ok"},
            ).status_code,
            403,
        )
        reviewed = self.client.post(
            f"/obligations/{report_id}/review",
            headers=self.headers("robin", "reviewer"),
            json={"decision": "accepted", "note": "Looks complete."},
        )
        self.assertEqual(reviewed.status_code, 200, reviewed.text)
        self.assertEqual(reviewed.json()["status"], "accepted")
        exported = self.client.get(f"/obligations/{report_id}/export?format=csv", headers=self.headers())
        self.assertEqual(exported.status_code, 200)
        self.assertIn("obligation_id", exported.text)

    def test_agent_flow(self):
        fake_result = {
            "goal": "breach notification",
            "plan": ["breach notification"],
            "verdict": "supported",
            "sufficiency": {"coverage": 1.0, "source_diversity": 1.0, "support": 0.9,
                            "contradiction": 0.0, "score": 0.95},
            "requires_review": False,
            "termination": "evidence sufficient",
            "steps": 2,
            "elapsed_ms": 5.0,
            "evidence": [],
            "verifications": [],
            "contradictions": [],
            "trace": [],
        }
        with (
            patch("app.api.agent.EvidenceAgent") as agent,
            patch("app.api.agent.single_shot", return_value={"verdict": "insufficient_evidence"}),
        ):
            agent.return_value.run.return_value = dict(fake_result)
            created = self.client.post(
                "/agent/investigate", headers=self.headers(),
                json={"goal": "breach notification", "compare": True},
            )
        self.assertEqual(created.status_code, 201, created.text)
        self.assertEqual(created.json()["verdict"], "supported")
        self.assertIn("comparison", created.json()["result"])
        run_id = created.json()["id"]
        self.assertEqual(
            self.client.get(f"/agent/runs/{run_id}", headers=self.headers("robin", "reviewer")).status_code,
            200,
        )
        self.assertEqual(
            self.client.post(
                f"/agent/runs/{run_id}/review", headers=self.headers(),
                json={"decision": "accepted", "note": "ok"},
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.get(f"/agent/runs/{run_id}/export", headers=self.headers()).status_code,
            200,
        )

    def test_obligation_report_is_owner_scoped(self):
        created = self.client.post(
            "/obligations/analyze", headers=self.headers(),
            json={"document_ids": ["policy"], "use_nli": False},
        ).json()
        self.assertEqual(
            self.client.get(
                f"/obligations/{created['id']}",
                headers=self.headers("robin", "reviewer"),
            ).status_code,
            200,
        )


if __name__ == "__main__":
    unittest.main()
