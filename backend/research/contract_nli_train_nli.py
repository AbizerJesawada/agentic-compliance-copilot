"""Trained ContractNLI classifier with calibrated abstention.

The zero-shot cross-encoder reached only 0.4136 macro-F1 on dev. This harness
trains a supervised classifier on the official ``train`` split using the same
retrieved evidence that inference will see. It combines word/character TF-IDF
with explicit compliance features (numeric limits, negation, modality, lexical
coverage) and evaluates on ``dev``. The ``test`` split stays reserved.

The symbolic layer is deliberately narrow: it only forces ``NotMentioned`` when
retrieval found no usable evidence, and it applies a calibrated confidence
floor. Everything else is learned.
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from time import perf_counter
from zipfile import ZipFile

import numpy as np
from scipy.sparse import csr_matrix, hstack

from research.contract_nli_nli import LABELS, metrics, retrieve
from research.contract_nli_retrieval import idf_weights, load_split, term_set

NUMBER = re.compile(r"\b\d+(?:\.\d+)?\b")
NEGATION = re.compile(
    r"\b(?:not|no|never|without|except|unless|excluding|prohibit(?:ed)?|"
    r"shall\s+not|must\s+not|may\s+not)\b",
    re.IGNORECASE,
)
MODAL = re.compile(r"\b(?:shall|must|will|may|should|required|entitled|permitted)\b", re.IGNORECASE)


def evidence_text(row: dict, top_k: int) -> tuple[str, list[int]]:
    selected = retrieve(row, top_k)
    return "\n".join(row["spans"][index] for index in selected), selected


def dense_features(row: dict, premise: str, selected: list[int], top_k: int) -> list[float]:
    hypothesis = row["hypothesis"]
    query_terms = term_set(hypothesis)
    evidence_terms = term_set(premise)
    spans = row["spans"]
    span_terms = [term_set(span) for span in spans]
    weights = idf_weights(span_terms)
    total_weight = max(1e-9, sum(weights.get(term, 0.0) for term in query_terms))
    coverage = sum(weights.get(term, 0.0) for term in query_terms & evidence_terms) / total_weight
    numbers = set(NUMBER.findall(hypothesis))
    evidence_numbers = set(NUMBER.findall(premise))
    return [
        coverage,
        len(query_terms & evidence_terms) / max(1, len(query_terms)),
        len(query_terms & evidence_terms) / max(1, len(query_terms | evidence_terms)),
        float(bool(numbers) and bool(numbers & evidence_numbers)),
        float(bool(numbers) and not (numbers & evidence_numbers)),
        float(bool(NEGATION.search(hypothesis)) == bool(NEGATION.search(premise))),
        float(bool({match.group(0).lower() for match in MODAL.finditer(hypothesis)}
                   & {match.group(0).lower() for match in MODAL.finditer(premise)})),
        len(selected) / max(1, top_k),
        min(1.0, len(premise.split()) / 200.0),
        min(1.0, len(hypothesis.split()) / 60.0),
    ]


def build_dataset(path: str, split: str, top_k: int, limit: int | None = None):
    with ZipFile(path) as archive:
        rows = load_split(archive, split)
    if limit:
        rows = rows[:limit]
    texts, dense, labels, selected_rows = [], [], [], []
    for index, row in enumerate(rows, 1):
        premise, selected = evidence_text(row, top_k)
        texts.append(premise + " \n[CLAIM]\n " + row["hypothesis"])
        dense.append(dense_features(row, premise, selected, top_k))
        labels.append(row["label"])
        selected_rows.append({"row": row, "premise": premise, "selected": selected})
        if index % 1000 == 0:
            print(f"  prepared {index}/{len(rows)}", flush=True)
    return texts, np.asarray(dense, dtype=float), labels, selected_rows


def predict_with_abstention(model, text_x, dense_x, threshold: float) -> tuple[list[str], list[float]]:
    probabilities = model.predict_proba(hstack([text_x, csr_matrix(dense_x)]))
    classes = list(model.classes_)
    predictions, confidence = [], []
    for row in probabilities:
        best = int(np.argmax(row))
        label = classes[best]
        score = float(row[best])
        if score < threshold:
            label = "NotMentioned"
        predictions.append(label)
        confidence.append(score)
    return predictions, confidence


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--top-k", type=int, default=4)
    parser.add_argument("--save", help="Optional path to persist the trained model bundle.")
    args = parser.parse_args()

    started = perf_counter()
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import FeatureUnion

    print("preparing train split...", flush=True)
    train_text, train_dense, train_labels, _ = build_dataset(
        args.archive, "train", args.top_k, args.limit,
    )
    print(f"train rows={len(train_labels)} elapsed={perf_counter() - started:.0f}s", flush=True)
    print("preparing dev split...", flush=True)
    dev_text, dev_dense, dev_labels, dev_rows = build_dataset(args.archive, "dev", args.top_k)
    print(f"dev rows={len(dev_labels)} elapsed={perf_counter() - started:.0f}s", flush=True)

    vectorizer = FeatureUnion([
        ("word", TfidfVectorizer(
            ngram_range=(1, 2), min_df=2, max_features=60_000,
            sublinear_tf=True, strip_accents="unicode",
        )),
        ("char", TfidfVectorizer(
            analyzer="char_wb", ngram_range=(3, 5), min_df=2,
            max_features=60_000, sublinear_tf=True,
        )),
    ])
    train_text_x = vectorizer.fit_transform(train_text)
    dev_text_x = vectorizer.transform(dev_text)
    print(f"vectorised in {perf_counter() - started:.0f}s", flush=True)

    best = None
    for c_value in (0.3, 1.0, 3.0):
        model = LogisticRegression(
            C=c_value, max_iter=3000, class_weight="balanced", random_state=0,
        )
        model.fit(hstack([train_text_x, csr_matrix(train_dense)]), train_labels)
        raw = model.predict(hstack([dev_text_x, csr_matrix(dev_dense)]))
        report = metrics(dev_labels, list(raw))
        print(f"C={c_value} dev macro_f1={report['macro_f1']} accuracy={report['accuracy']}",
              flush=True)
        if best is None or report["macro_f1"] > best[0]["macro_f1"]:
            best = (report, c_value, model)

    base_report, best_c, model = best
    print("tuning abstention threshold...", flush=True)
    threshold_rows = []
    for threshold in (0.0, 0.30, 0.35, 0.40, 0.45, 0.50, 0.55, 0.60):
        predicted, confidence = predict_with_abstention(
            model, dev_text_x, dev_dense, threshold,
        )
        report = metrics(dev_labels, predicted)
        threshold_rows.append({"threshold": threshold, **report})
        print(f"threshold={threshold} macro_f1={report['macro_f1']} "
              f"accuracy={report['accuracy']}", flush=True)
    chosen = max(threshold_rows, key=lambda item: (item["macro_f1"], item["accuracy"]))
    predicted, confidence = predict_with_abstention(
        model, dev_text_x, dev_dense, chosen["threshold"],
    )
    final = metrics(dev_labels, predicted)

    # Symbolic guard: no lexical evidence at all means NotMentioned regardless
    # of the classifier's confidence. This is the only hard override.
    guarded = []
    overrides = 0
    for row, label in zip(dev_rows, predicted):
        if not row["selected"]:
            if label != "NotMentioned":
                overrides += 1
            guarded.append("NotMentioned")
        else:
            guarded.append(label)
    guarded_report = metrics(dev_labels, guarded)

    result = {
        "benchmark": "ContractNLI trained classifier",
        "train_split": "train",
        "evaluation_split": "dev",
        "top_k": args.top_k,
        "best_C": best_c,
        "elapsed_seconds": round(perf_counter() - started, 1),
        "raw": base_report,
        "threshold_sweep": threshold_rows,
        "chosen_threshold": chosen["threshold"],
        "calibrated": final,
        "symbolic_guard": guarded_report,
        "symbolic_overrides": overrides,
        "mean_confidence": round(sum(confidence) / len(confidence), 4),
        "label_distribution": dict(Counter(dev_labels)),
    }
    if args.save:
        from pathlib import Path
        import joblib
        destination = Path(args.save)
        destination.parent.mkdir(parents=True, exist_ok=True)
        joblib.dump({
            "vectorizer": vectorizer,
            "model": model,
            "threshold": chosen["threshold"],
            "labels": LABELS,
            "top_k": args.top_k,
            "metadata": {
                "train_split": "train",
                "evaluation_split": "dev",
                "dev_macro_f1": guarded_report["macro_f1"],
                "dev_accuracy": guarded_report["accuracy"],
            },
        }, destination)
        result["saved_to"] = str(destination)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
