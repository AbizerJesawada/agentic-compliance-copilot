import time
import unittest
from unittest.mock import patch

from app.services.answer_grounding import verify_answer
from app.agent.tools import Tool, ToolRegistry
from app.agent.runtime import EvidenceAgent


class CriticalGroundingTests(unittest.TestCase):
    def check(self, claim, evidence, supported):
        report = verify_answer(claim, [{"text": evidence}], use_nli=False)
        self.assertEqual(not report.should_abstain, supported, report.as_dict())

    def test_deadline_change_rejected(self):
        self.check("The controller must notify the authority within 24 hours [1].",
                   "The controller must notify the authority within 72 hours.", False)

    def test_time_units_are_not_interchangeable(self):
        self.check("The controller must notify the authority within 24 days [1].",
                   "The controller must notify the authority within 24 hours.", False)

    def test_equivalent_durations_are_allowed(self):
        self.check("The controller must notify the authority within 1 day [1].",
                   "The controller must notify the authority within 24 hours.", True)

    def test_negation_reversal_rejected(self):
        self.check("The vendor may retain personal data after termination [1].",
                   "The vendor may not retain personal data after termination.", False)

    def test_permission_promoted_to_obligation_rejected(self):
        self.check("The vendor must retain personal data [1].", "The vendor may retain personal data.", False)

    def test_omitted_condition_rejected(self):
        self.check("The vendor must destroy records [1].",
                   "The vendor must destroy records unless a legal hold applies.", False)

    def test_citation_number_is_not_a_sourced_number(self):
        self.check("The vendor must retain records for 1 year [1].",
                   "The vendor must retain records for 7 years.", False)

    def test_one_unsupported_sentence_forces_fallback(self):
        self.check("Records must be encrypted [1]. Records must be encrypted [1]. Records are public [1].",
                   "Records must be encrypted.", False)

    def test_other_sentence_negation_does_not_poison_exact_quote(self):
        self.check("Records must be encrypted [1].",
                   "Records must be encrypted. Records must not be disclosed.", True)

    def test_short_uncited_claim_is_checked(self):
        self.check("Encryption prohibited.", "Encryption prohibited.", False)

    def test_model_cannot_override_critical_numeric_mismatch(self):
        with patch("app.services.answer_grounding._nli_support", return_value=(True, 0.99)):
            result = verify_answer("Retain records for 30 days [1].", [{"text": "Retain records for 90 days."}], use_nli=True)
        self.assertTrue(result.should_abstain)


class AgentSafetyTests(unittest.TestCase):
    def test_slow_tool_does_not_exceed_request_budget(self):
        def slow(query, top_k):
            time.sleep(0.15)
            return {"matches": []}
        tools = ToolRegistry([Tool("search", "slow read-only search", slow)])
        start = time.perf_counter()
        result = EvidenceAgent(tools).run("Check breach records", budget_seconds=0.03)
        self.assertLess(time.perf_counter() - start, 0.12)
        self.assertEqual(result["termination"], "tool_deadline_exceeded")
        self.assertTrue(result["requires_review"])
        time.sleep(0.16)  # Let the bounded worker finish before test teardown.

    def test_lexical_only_support_stays_behind_human_review(self):
        from app.agent.runtime import single_shot
        claim = "The controller must notify the authority within 72 hours of a breach."
        tools = ToolRegistry([
            Tool("search", "fixture", lambda **_: {"matches": [
                {"text": claim, "metadata": {"source_path": "record.txt"}, "score": 1.0}
            ]}),
            Tool("verify", "lexical fixture", lambda **_: {
                "method": "lexical", "support": 1.0, "contradiction": 0.0, "relation": "supports",
            }),
        ])
        agent = EvidenceAgent(tools).run(claim)
        baseline = single_shot(claim, tools=tools)
        self.assertEqual(agent["verdict"], "needs_review")
        self.assertTrue(agent["requires_review"])
        self.assertEqual(baseline["verdict"], "needs_review")
        self.assertTrue(baseline["requires_review"])

    def test_filename_alone_cannot_establish_primary_authority(self):
        from app.agent.models import AgentState
        state = AgentState(goal="Records are retained for 24 hours.")
        state.evidence = [{"text": "Records are not retained for 72 hours.",
                           "metadata": {"source_path": "trusted-primary-audit-log.txt"}}]
        provenance = EvidenceAgent().provenance(state)
        self.assertFalse(provenance["primary_contradiction"])


if __name__ == "__main__":
    unittest.main()
