import argparse
import json
from pathlib import Path
from statistics import median
from time import perf_counter

from app.services.change_impact import analyze


def document(name: str, text: str) -> dict:
    return {"id": name, "name": name, "text": text}


def evaluate(cases: list[dict], expand: bool) -> dict:
    correct = found = labeled = 0
    outcomes = []
    elapsed = []
    for case in cases:
        start = perf_counter()
        report = analyze(
            document("old", case["before"]), document("new", case["after"]),
            [document(name, text) for name, text in case["policies"].items()],
            expand=expand,
        )
        elapsed.append((perf_counter() - start) * 1000)
        actual = {item["document_id"] for change in report["changes"] for item in change["evidence"]}
        expected = set(case["expected"])
        correct += len(actual & expected)
        found += len(actual)
        labeled += len(expected)
        outcomes.append({"case": case["name"], "missing": sorted(expected - actual), "unexpected": sorted(actual - expected)})
    return {
        "precision": correct / found if found else None,
        "recall": correct / labeled if labeled else None,
        "median_ms": round(median(elapsed), 3),
        "cases": outcomes,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare policy retrieval modes on labeled cases.")
    parser.add_argument("--cases", type=Path, default=Path("../sample-data/impact_cases.json"))
    args = parser.parse_args()
    cases = json.loads(args.cases.read_text(encoding="utf-8"))
    print(json.dumps({
        "direct": evaluate(cases, False),
        "adaptive": evaluate(cases, True),
    }, indent=2))


if __name__ == "__main__":
    main()
