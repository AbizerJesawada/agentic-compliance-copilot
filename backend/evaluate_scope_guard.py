"""Compare the scope gate against unchanged classifier outputs on authored scenarios."""

from datetime import date
from json import dumps

from app.services.evidence_investigation import investigate


START, END = date(2026, 6, 1), date(2026, 6, 30)
CLAIMS = (
    "Finance operators review supplier accounts every quarter.",
    "Operations staff encrypt production database backups daily.",
    "Payroll administrators revoke warehouse accounts within one day.",
    "Service managers publish verified recovery reports every month.",
    "Security reviewers archive privileged access logs after investigation.",
)
SCENARIOS = (
    (("applicable",), ("supports",), END, "potential_support"),
    (("applicable",), ("contradicts",), END, "potential_contradiction"),
    (("excluded",), ("contradicts",), END, "insufficient_evidence"),
    (("unconfirmed",), ("supports",), END, "insufficient_evidence"),
    (("applicable",), ("contradicts",), date(2026, 5, 30), "no_dated_evidence_in_period"),
    (("applicable", "excluded"), ("supports", "contradicts"), END, "potential_support"),
    (("applicable", "applicable"), ("supports", "contradicts"), END, "conflicting_evidence"),
)


def evaluate():
    results = {}
    for guarded in (False, True):
        totals = {"cases": 0, "correct_findings": 0, "false_contradiction_findings": 0, "model_calls": 0}
        for claim in CLAIMS:
            for scopes, relations, observed, expected in SCENARIOS:
                documents = [
                    {"id": str(index), "name": f"Record {index}", "observed_on": observed,
                     "text": f"Review record {index}. {claim}",
                     "applicability": scope if guarded else "unclassified"}
                    for index, scope in enumerate(scopes)
                ]

                def simulate(_claim, candidates):
                    return {"assessments": [
                        {"candidate_id": row["candidate_id"], "relation": relations[int(row["document_id"])]}
                        for row in candidates
                    ]}

                report = investigate(claim, documents, START, END, use_model=True, assessor=simulate)
                actual = report["finding"]
                polarity = {"conflicting_evidence", "potential_contradiction"}
                totals["cases"] += 1
                totals["correct_findings"] += actual == expected
                totals["false_contradiction_findings"] += actual in polarity and expected not in polarity
                totals["model_calls"] += report["trace"]["model_calls"]
        results["scope_gate" if guarded else "baseline"] = totals
    return results


if __name__ == "__main__":
    print(dumps(evaluate(), indent=2))
