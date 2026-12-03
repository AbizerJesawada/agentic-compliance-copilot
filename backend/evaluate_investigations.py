"""Compare retrieval modes on labeled synthetic audit evidence."""

import argparse
import json
from collections import Counter
from datetime import date
from pathlib import Path

from app.services.evidence_investigation import investigate, retrieve


START, END = date(2026, 4, 1), date(2026, 6, 30)
CASES = Path(__file__).resolve().parent.parent / "sample-data" / "investigation_cases.json"


def evaluate(live: bool) -> dict:
    cases = json.loads(CASES.read_text(encoding="utf-8"))
    results = {"direct": Counter(), "adaptive": Counter()}
    model_outcomes = Counter()
    confusion = Counter()
    model_correct = 0
    details = []
    for case in cases:
        labels = {identifier: relation for identifier, _, _, relation in case["sources"] if relation}
        documents = [
            {"id": identifier, "name": identifier, "observed_on": observed and date.fromisoformat(observed),
             "text": quote}
            for identifier, observed, quote, _ in case["sources"]
        ]
        row = {"id": case["id"]}
        for name in results:
            candidates, _, _ = retrieve(case["claim"], documents, START, END, adaptive=name == "adaptive")
            selected = {item["document_id"] for item in candidates}
            results[name].update(tp=len(selected & labels.keys()), fp=len(selected - labels.keys()),
                                 fn=len(labels.keys() - selected))
            row[name] = {"missing": sorted(labels.keys() - selected), "unexpected": sorted(selected - labels.keys())}
        if live:
            report = investigate(case["claim"], documents, START, END, use_model=True)
            model_outcomes[report["trace"]["model_status"]] += 1
            model_correct += report["finding"] == case["finding"]
            row["model"] = {"expected": case["finding"], "observed": report["finding"],
                            "status": report["trace"]["model_status"]}
            for item in report["evidence"]:
                expected = labels.get(item["document_id"], "insufficient")
                confusion[(expected, item["relation"])] += 1
        details.append(row)
    output = {"cases": len(cases), "details": details}
    for name, counts in results.items():
        tp, fp, fn = (counts[key] for key in ("tp", "fp", "fn"))
        output[name] = {
            "matched_expected": tp, "unexpected": fp, "missed": fn,
            "precision": round(tp / (tp + fp), 3) if tp + fp else None,
            "recall": round(tp / (tp + fn), 3) if tp + fn else None,
        }
    if live:
        output["live_model"] = {
            "correct_findings": model_correct, "statuses": dict(model_outcomes),
            "relations": [{"expected": key[0], "observed": key[1], "count": count}
                          for key, count in sorted(confusion.items())],
        }
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Send the bundled synthetic cases to Gemini.")
    args = parser.parse_args()
    if args.live:
        from dotenv import load_dotenv

        load_dotenv()
    print(json.dumps(evaluate(args.live), indent=2))
