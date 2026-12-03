"""Compare single-shot and adaptive plans using the actual local investigation path."""

import json
from datetime import date
from time import perf_counter

from app.services.evidence_investigation import investigate


OBSERVED = date(2026, 6, 30)
START = date(2026, 6, 1)
# Keep the cases and judgments fixed across both runs.
CASES = [
    ("backup", "All payroll backups were encrypted.", "Payroll backups were encrypted on all servers.",
     "The finance audit found payroll backups were not encrypted on server P-13.", "conflicting_evidence"),
    ("offboarding", "All contractor accounts closed within one day.", "Contractor accounts closed on the day of departure.",
     "Contractor accounts were closed after five days for ticket K-1.", "conflicting_evidence"),
    ("approval", "Vendor contracts require legal approval.", "Vendor contracts require legal approval before signing.",
     "Vendor contracts in the approval register also require legal approval.", "potential_support"),
    ("access", "All privileged access was removed within 24 hours.", "Privileged access was not removed within 24 hours.",
     "Privileged access remediation logged removal after three days.", "potential_contradiction"),
    ("review", "The June payroll review was completed.", "The June payroll review is mandatory.",
     "The payroll review is listed in the June plan; completion is not recorded.", "insufficient_evidence"),
]


def evaluate():
    results = {"single": [], "adaptive": []}
    for identifier, claim, primary, further, expected in CASES:
        passages = [
            primary, "Draft planning notes. " + claim, "The intake form has a field titled: " + claim,
            "The review checklist repeats the question: " + claim, further,
            "Archive index only. The description says: " + claim,
        ]
        documents = [{"id": str(index), "name": str(index), "text": text, "observed_on": OBSERVED}
                     for index, text in enumerate(passages)]
        for adaptive, name in ((False, "single"), (True, "adaptive")):
            start = perf_counter()
            outcome = investigate(claim, documents, START, OBSERVED, use_model=True,
                                  provider="ollama", adaptive_plan=adaptive)
            results[name].append({"case": identifier, "expected": expected, "actual": outcome["finding"],
                                  "calls": outcome["trace"]["model_calls"],
                                  "status": outcome["trace"]["model_status"],
                                  "plan": [step["action"] for step in outcome["trace"]["plan"]],
                                  "seconds": round(perf_counter() - start, 2)})
    return {name: {"correct": sum(row["expected"] == row["actual"] for row in rows), "cases": rows}
            for name, rows in results.items()}


if __name__ == "__main__":
    print(json.dumps(evaluate(), indent=2))
