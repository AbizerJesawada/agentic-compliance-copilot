"""Evaluate obligation extraction and conflict detection on a hand-labelled set.

The benchmark lives in ``sample-data/obligation-benchmark``. It is intentionally
small but realistic: four documents, 19 obligations, three cross-document or
within-document conflicts, and explicit exception/dependency edges. Reports
precision, recall, F1, and field-level accuracy so regressions are visible.
"""

from __future__ import annotations

import argparse
import json
from difflib import SequenceMatcher
from pathlib import Path

from app.obligations.conflicts import detect_conflicts
from app.obligations.evidence_tests import compile_evidence_tests
from app.obligations.extract import canonical_action, extract_obligations
from app.obligations.graph import build_edges


def normalise(text: str) -> str:
    return " ".join((text or "").split()).strip().lower()


def similarity(left: str, right: str) -> float:
    return SequenceMatcher(None, normalise(left), normalise(right)).ratio()


def load_benchmark(root: Path) -> tuple[list[dict], dict]:
    gold = json.loads((root / "gold.json").read_text(encoding="utf-8"))
    documents = []
    for document in gold["documents"]:
        text = (root / document["file"]).read_text(encoding="utf-8")
        documents.append({"id": document["id"], "name": document["file"], "text": text})
    return documents, gold


def match_obligations(predicted: list, gold_rows: list[dict]) -> dict:
    """Greedy one-to-one match by quote similarity."""
    pairs = []
    for predicted_index, obligation in enumerate(predicted):
        for gold_index, gold_row in enumerate(gold_rows):
            score = similarity(obligation.quote, gold_row["quote"])
            if score >= 0.90:
                pairs.append((score, predicted_index, gold_index))
    pairs.sort(reverse=True)
    used_predicted, used_gold, matches = set(), set(), {}
    for score, predicted_index, gold_index in pairs:
        if predicted_index in used_predicted or gold_index in used_gold:
            continue
        used_predicted.add(predicted_index)
        used_gold.add(gold_index)
        matches[gold_index] = (predicted_index, score)
    return matches


def field_accuracy(predicted: list, gold_rows: list[dict], matches: dict) -> dict:
    checks = {"modality": 0, "action": 0, "actor": 0, "deadline_hours": 0,
              "exception": 0, "deadline_text": 0}
    totals = {key: 0 for key in checks}
    for gold_index, (predicted_index, _) in matches.items():
        obligation = predicted[predicted_index]
        gold_row = gold_rows[gold_index]
        totals["modality"] += 1
        checks["modality"] += int(obligation.modality == gold_row["modality"])
        totals["action"] += 1
        checks["action"] += int(canonical_action(obligation.action) == canonical_action(gold_row["action"]))
        totals["actor"] += 1
        checks["actor"] += int(
            normalise(gold_row.get("actor_contains", "")) in normalise(obligation.actor or "")
        )
        if "deadline_hours" in gold_row:
            totals["deadline_hours"] += 1
            checks["deadline_hours"] += int(
                (obligation.deadline_hours is None and gold_row["deadline_hours"] is None)
                or (
                    obligation.deadline_hours is not None
                    and gold_row["deadline_hours"] is not None
                    and abs(obligation.deadline_hours - gold_row["deadline_hours"]) < 1e-6
                )
            )
        if "exception_contains" in gold_row:
            totals["exception"] += 1
            expected = normalise(gold_row.get("exception_contains") or "")
            checks["exception"] += int(expected in normalise(obligation.exception or "") if expected else not obligation.exception)
        if "deadline_contains" in gold_row:
            totals["deadline_text"] += 1
            checks["deadline_text"] += int(
                normalise(gold_row["deadline_contains"]) in normalise(obligation.deadline or "")
            )
    return {
        key: round(checks[key] / totals[key], 4) if totals[key] else None
        for key in checks
    }


def conflict_key(quote_left: str, quote_right: str, kind: str) -> tuple[str, str, str]:
    left, right = sorted((normalise(quote_left), normalise(quote_right)))
    return left, right, kind


def evaluate(root: Path) -> dict:
    documents, gold = load_benchmark(root)
    predicted = []
    for document in documents:
        predicted.extend(extract_obligations(document))
    gold_rows = gold["obligations"]
    matches = match_obligations(predicted, gold_rows)

    true_positive = len(matches)
    precision = true_positive / max(1, len(predicted))
    recall = true_positive / max(1, len(gold_rows))
    f1 = 2 * precision * recall / max(1e-9, precision + recall)

    conflicts = detect_conflicts(predicted, use_nli=False)
    quote_to_obligation = {normalise(obligation.quote): obligation.id for obligation in predicted}
    gold_conflicts = {
        conflict_key(row["left"], row["right"], row["kind"])
        for row in gold["conflicts"]
    }
    predicted_conflicts = set()
    for conflict in conflicts:
        left = next((item for item in predicted if item.id == conflict.obligation_a), None)
        right = next((item for item in predicted if item.id == conflict.obligation_b), None)
        if left and right:
            predicted_conflicts.add(conflict_key(left.quote, right.quote, conflict.kind))
    conflict_tp = len(gold_conflicts & predicted_conflicts)
    conflict_precision = conflict_tp / max(1, len(predicted_conflicts))
    conflict_recall = conflict_tp / max(1, len(gold_conflicts))
    conflict_f1 = 2 * conflict_precision * conflict_recall / max(1e-9, conflict_precision + conflict_recall)

    evidence_tests = compile_evidence_tests(predicted)
    edges = build_edges(predicted, documents)
    gold_edges = {
        (normalise(row["source"]), normalise(row["target"]), row["kind"])
        for row in gold.get("edges", [])
    }
    evaluated_kinds = {row["kind"] for row in gold.get("edges", [])}
    predicted_edges = {
        (normalise(edge["source_quote"]), normalise(edge["target_quote"]), edge["kind"])
        for edge in edges if edge["kind"] in evaluated_kinds
    }
    edge_tp = len(gold_edges & predicted_edges)
    edge_precision = edge_tp / max(1, len(predicted_edges))
    edge_recall = edge_tp / max(1, len(gold_edges))
    edge_f1 = 2 * edge_precision * edge_recall / max(1e-9, edge_precision + edge_recall)
    edge_kinds = sorted({row["kind"] for row in gold.get("edges", [])}
                        | {edge["kind"] for edge in edges})
    edges_by_kind = {}
    for kind in edge_kinds:
        kind_gold = {item for item in gold_edges if item[2] == kind}
        kind_predicted = {item for item in predicted_edges if item[2] == kind}
        if not kind_gold and not kind_predicted:
            continue
        kind_tp = len(kind_gold & kind_predicted)
        kind_precision = kind_tp / max(1, len(kind_predicted))
        kind_recall = kind_tp / max(1, len(kind_gold))
        edges_by_kind[kind] = {
            "gold": len(kind_gold),
            "predicted": len(kind_predicted),
            "true_positive": kind_tp,
            "precision": round(kind_precision, 4),
            "recall": round(kind_recall, 4),
            "f1": round(
                2 * kind_precision * kind_recall
                / max(1e-9, kind_precision + kind_recall),
                4,
            ),
        }
    return {
        "benchmark": gold["name"],
        "documents": len(documents),
        "predicted_obligations": len(predicted),
        "gold_obligations": len(gold_rows),
        "extraction": {
            "matched": true_positive,
            "precision": round(precision, 4),
            "recall": round(recall, 4),
            "f1": round(f1, 4),
            "field_accuracy": field_accuracy(predicted, gold_rows, matches),
            "unmatched_gold": [
                row["quote"] for index, row in enumerate(gold_rows) if index not in matches
            ],
            "unmatched_predicted": [
                obligation.quote for index, obligation in enumerate(predicted)
                if index not in {value[0] for value in matches.values()}
            ],
        },
        "conflicts": {
            "predicted": len(predicted_conflicts),
            "gold": len(gold_conflicts),
            "true_positive": conflict_tp,
            "precision": round(conflict_precision, 4),
            "recall": round(conflict_recall, 4),
            "f1": round(conflict_f1, 4),
            "missing": sorted(" || ".join(item) for item in (gold_conflicts - predicted_conflicts)),
            "spurious": sorted(" || ".join(item) for item in (predicted_conflicts - gold_conflicts)),
        },
        "edges": {
            "predicted_total": len(edges),
            "predicted_by_kind": {
                kind: sum(1 for edge in edges if edge["kind"] == kind)
                for kind in sorted({edge["kind"] for edge in edges})
            },
            "evaluated_kinds": sorted(evaluated_kinds),
            "gold": len(gold_edges),
            "true_positive": edge_tp,
            "precision": round(edge_precision, 4),
            "recall": round(edge_recall, 4),
            "f1": round(edge_f1, 4),
            "by_kind": edges_by_kind,
            "missing": sorted(" || ".join(item) for item in (gold_edges - predicted_edges)),
            "spurious": sorted(" || ".join(item) for item in (predicted_edges - gold_edges)),
        },
        "evidence_tests": {
            "compiled": len(evidence_tests),
            "coverage": round(len(evidence_tests) / max(1, len(predicted)), 4),
            "all_have_procedure": all(test["procedure"] for test in evidence_tests),
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root", default="sample-data/obligation-benchmark",
        help="Directory containing gold.json and the benchmark documents.",
    )
    args = parser.parse_args()
    print(json.dumps(evaluate(Path(args.root)), indent=2))
