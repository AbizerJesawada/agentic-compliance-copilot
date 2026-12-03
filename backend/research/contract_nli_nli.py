"""NLI experiments for ContractNLI claim classification.

Retrieves document-local evidence spans with the strongest lexical baseline from
the retrieval study, then classifies each hypothesis with a pretrained NLI
cross-encoder. Development data selects thresholds; the test split is reserved
for the final evaluation.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import PurePosixPath
from time import perf_counter
from zipfile import ZipFile

from research.contract_nli_retrieval import (
    idf_weights,
    load_split,
    rank,
    term_set,
    tokenize,
)

LABELS = ["Entailment", "Contradiction", "NotMentioned"]
NLI_TO_LABEL = {0: "Contradiction", 1: "Entailment", 2: "NotMentioned"}


def retrieve(row: dict, top_k: int = 4) -> list[int]:
    spans = row["spans"]
    terms = [term_set(span) for span in spans]
    weights = idf_weights(terms)
    query = term_set(row["hypothesis"])
    scores = [sum(weights.get(term, 0.0) for term in query & span_terms) for span_terms in terms]
    return rank(scores, top_k)


def metrics(expected: list[str], predicted: list[str]) -> dict:
    confusion = Counter(zip(expected, predicted))
    per_label = {}
    for label in LABELS:
        true_positive = confusion[(label, label)]
        predicted_positive = sum(count for (_, actual), count in confusion.items() if actual == label)
        actual_positive = sum(count for (expected_label, _), count in confusion.items()
                              if expected_label == label)
        precision = true_positive / predicted_positive if predicted_positive else 0.0
        recall = true_positive / actual_positive if actual_positive else 0.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        per_label[label] = {
            "precision": round(precision, 4), "recall": round(recall, 4), "f1": round(f1, 4),
            "support": actual_positive,
        }
    macro = sum(item["f1"] for item in per_label.values()) / len(LABELS)
    accuracy = sum(left == right for left, right in zip(expected, predicted)) / len(expected)
    return {
        "accuracy": round(accuracy, 4),
        "macro_f1": round(macro, 4),
        "labels": per_label,
        "confusion": {f"{left} -> {right}": count for (left, right), count in sorted(confusion.items())},
    }


def decide(probabilities: list[float], mode: str, thresholds: dict[str, float]) -> tuple[str, float]:
    contradiction, entailment, neutral = probabilities
    if mode == "argmax":
        best = int(max(range(3), key=lambda index: probabilities[index]))
        return NLI_TO_LABEL[best], float(probabilities[best])
    if contradiction >= thresholds.get("contradiction", 0.5):
        return "Contradiction", float(contradiction)
    if entailment >= thresholds.get("entailment", 0.5):
        return "Entailment", float(entailment)
    return "NotMentioned", float(neutral)


def evaluate(path: str, split: str, model_name: str, limit: int | None, top_k: int = 4,
             aggregate: str = "concat", mode: str = "argmax",
             thresholds: dict[str, float] | None = None):
    started = perf_counter()
    with ZipFile(path) as archive:
        rows = load_split(archive, split)
    if limit:
        rows = rows[:limit]
    from sentence_transformers import CrossEncoder
    model = CrossEncoder(model_name, max_length=512, device="cpu")
    print(f"loaded {model_name} in {perf_counter() - started:.1f}s", flush=True)
    print("labels:", model.model.config.id2label, flush=True)
    thresholds = thresholds or {}

    expected, predicted, confidence = [], [], []
    no_evidence = 0
    for index, row in enumerate(rows, 1):
        selected = retrieve(row, top_k)
        if not selected:
            predicted.append("NotMentioned")
            expected.append(row["label"])
            confidence.append(0.0)
            no_evidence += 1
            continue
        if aggregate == "span":
            pairs = [(row["spans"][span], row["hypothesis"]) for span in selected]
            probabilities = model.predict(pairs, apply_softmax=True)
            contradiction = max(float(item[0]) for item in probabilities)
            entailment = max(float(item[1]) for item in probabilities)
            neutral = max(0.0, 1.0 - max(contradiction, entailment))
            label, score = decide([contradiction, entailment, neutral], mode, thresholds)
        else:
            premise = "\n".join(row["spans"][span] for span in selected)
            probabilities = model.predict([(premise, row["hypothesis"])], apply_softmax=True)[0]
            label, score = decide([float(item) for item in probabilities], mode, thresholds)
        predicted.append(label)
        expected.append(row["label"])
        confidence.append(score)
        if index % 100 == 0:
            print(f"  {index}/{len(rows)} elapsed={perf_counter() - started:.0f}s", flush=True)
    return {
        "benchmark": "ContractNLI NLI classification",
        "split": split,
        "model": model_name,
        "top_k": top_k,
        "aggregate": aggregate,
        "mode": mode,
        "thresholds": thresholds,
        "elapsed_seconds": round(perf_counter() - started, 1),
        "no_evidence": no_evidence,
        "majority_label": Counter(expected).most_common(1)[0][0],
        "majority": metrics(expected, [Counter(expected).most_common(1)[0][0]] * len(expected)),
        **metrics(expected, predicted),
        "mean_confidence": round(sum(confidence) / len(confidence), 4),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive")
    parser.add_argument("--split", default="dev", choices=("dev", "test"))
    parser.add_argument("--model", default="cross-encoder/nli-deberta-v3-xsmall")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--top-k", type=int, default=4)
    parser.add_argument("--aggregate", choices=("concat", "span"), default="concat")
    parser.add_argument("--mode", choices=("argmax", "threshold"), default="argmax")
    parser.add_argument("--contradiction-threshold", type=float, default=0.5)
    parser.add_argument("--entailment-threshold", type=float, default=0.5)
    args = parser.parse_args()
    thresholds = {"contradiction": args.contradiction_threshold,
                  "entailment": args.entailment_threshold}
    print(json.dumps(evaluate(
        args.archive, args.split, args.model, args.limit, args.top_k,
        args.aggregate, args.mode, thresholds,
    ), indent=2))
