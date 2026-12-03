"""Supervised evidence reranking for ContractNLI.

The deterministic retrieval study showed that no single lexical heuristic beats
IDF-weighted coverage. This experiment asks a different question: can a small
learning-to-rank model combine the complementary signals (weighted lexical,
BM25, context, decomposition, hard compliance cues) into a better top-4?

Training uses the official ``train`` split. Evaluation uses ``dev``. The
``test`` split stays untouched for the final locked evaluation.
"""

from __future__ import annotations

import argparse
import json
import math
import re
from collections import Counter
from time import perf_counter
from zipfile import ZipFile

from research.contract_nli_retrieval import (
    BM25,
    evidence_bonus,
    idf_weights,
    load_split,
    rank,
    sub_queries,
    term_set,
    tokenize,
)

CHAR_N = 4


def char_ngrams(text: str, n: int = CHAR_N) -> set[str]:
    cleaned = re.sub(r"\s+", " ", (text or "").lower()).strip()
    if len(cleaned) < n:
        return {cleaned} if cleaned else set()
    return {cleaned[index:index + n] for index in range(len(cleaned) - n + 1)}


def cosine(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / math.sqrt(len(left) * len(right))


def reciprocal_rank(ranking: list[int]) -> dict[int, float]:
    return {index: 1.0 / (position + 1) for position, index in enumerate(ranking)}


def build_document_index(group: list[dict]) -> dict:
    spans = group[0]["spans"]
    span_terms = [term_set(span) for span in spans]
    context_terms = [
        set().union(*span_terms[max(0, index - 1):index + 2])
        for index in range(len(spans))
    ]
    return {
        "spans": spans,
        "span_terms": span_terms,
        "context_terms": context_terms,
        "weights": idf_weights(span_terms),
        "bm25": BM25([tokenize(span) for span in spans]),
        "char_sets": [char_ngrams(span) for span in spans],
    }


def candidate_features(row: dict, index: dict, span_index: int) -> dict:
    spans = index["spans"]
    span_terms = index["span_terms"]
    context_terms = index["context_terms"]
    weights = index["weights"]
    query_terms = term_set(row["hypothesis"])
    total_weight = max(1e-9, sum(weights.get(term, 0.0) for term in query_terms))
    terms = span_terms[span_index]
    matched = query_terms & terms
    weighted = sum(weights.get(term, 0.0) for term in matched) / total_weight
    lexical = len(matched) / max(1, len(query_terms))
    bm25 = index["bm25_scores"][span_index] / max(1e-9, index["bm25_max"])
    context = sum(weights.get(term, 0.0) for term in query_terms & context_terms[span_index]) / total_weight
    decompose_sum = index["decompose_sum"][span_index]
    decompose_max = index["decompose_max"][span_index]
    jaccard = len(matched) / max(1, len(query_terms | terms))
    return {
        "weighted": weighted,
        "lexical": lexical,
        "bm25": bm25,
        "context": context,
        "decompose_sum": decompose_sum,
        "decompose_max": decompose_max,
        "jaccard": jaccard,
        "evidence": weighted + evidence_bonus(row["hypothesis"], spans[span_index]),
        "char_cosine": cosine(index["hypothesis_chars"], index["char_sets"][span_index]),
        "span_length": math.log1p(len(tokenize(spans[span_index]))),
        "relative_position": span_index / max(1, len(spans) - 1),
        "is_first": 1.0 if span_index == 0 else 0.0,
        "is_last": 1.0 if span_index == len(spans) - 1 else 0.0,
        "rank_weighted": index["rank_weighted"].get(span_index, 0.0),
        "rank_bm25": index["rank_bm25"].get(span_index, 0.0),
        "rank_context": index["rank_context"].get(span_index, 0.0),
        "rank_decompose": index["rank_decompose"].get(span_index, 0.0),
        "rank_evidence": index["rank_evidence"].get(span_index, 0.0),
    }


FEATURES = [
    "weighted", "lexical", "bm25", "context", "decompose_sum", "decompose_max",
    "jaccard", "evidence", "char_cosine", "span_length", "relative_position",
    "is_first", "is_last", "rank_weighted", "rank_bm25", "rank_context",
    "rank_decompose", "rank_evidence",
]


def prepare_row(row: dict, index: dict) -> list[tuple[int, dict]]:
    spans = index["spans"]
    span_terms = index["span_terms"]
    weights = index["weights"]
    query_terms = term_set(row["hypothesis"])
    total_weight = max(1e-9, sum(weights.get(term, 0.0) for term in query_terms))

    weighted_scores = [sum(weights.get(term, 0.0) for term in query_terms & terms)
                       for terms in span_terms]
    lexical_scores = [len(query_terms & terms) for terms in span_terms]
    bm25_scores = index["bm25"].scores(tokenize(row["hypothesis"]))
    context_scores = [
        sum(weights.get(term, 0.0) for term in query_terms & terms) / total_weight
        for terms in index["context_terms"]
    ]
    decomposed = sub_queries(row["hypothesis"])
    decompose_sum = [0.0] * len(spans)
    decompose_max = [0.0] * len(spans)
    for clause in decomposed:
        clause_weight = max(1e-9, sum(weights.get(term, 0.0) for term in clause))
        for span_index, terms in enumerate(span_terms):
            score = sum(weights.get(term, 0.0) for term in clause & terms) / clause_weight
            decompose_sum[span_index] += score
            decompose_max[span_index] = max(decompose_max[span_index], score)
    if decomposed:
        decompose_sum = [score / len(decomposed) for score in decompose_sum]
    evidence_scores = [
        weighted_scores[span_index] / total_weight + evidence_bonus(row["hypothesis"], span)
        for span_index, span in enumerate(spans)
    ]

    index["bm25_scores"] = bm25_scores
    index["bm25_max"] = max(bm25_scores, default=1.0)
    index["decompose_sum"] = decompose_sum
    index["decompose_max"] = decompose_max
    index["hypothesis_chars"] = char_ngrams(row["hypothesis"])
    index["rank_weighted"] = reciprocal_rank(rank(weighted_scores, 20))
    index["rank_bm25"] = reciprocal_rank(rank(bm25_scores, 20))
    index["rank_context"] = reciprocal_rank(rank(context_scores, 20))
    index["rank_decompose"] = reciprocal_rank(rank(decompose_sum, 20))
    index["rank_evidence"] = reciprocal_rank(rank(evidence_scores, 20))

    candidates = set()
    for scores in (weighted_scores, lexical_scores, bm25_scores, context_scores,
                   decompose_sum, evidence_scores):
        candidates.update(rank(scores, 20))
    return [
        (span_index, candidate_features(row, index, span_index))
        for span_index in sorted(candidates)
    ]


def collect(path: str, split: str, limit: int | None = None) -> tuple[list[dict], list[dict], list[dict]]:
    with ZipFile(path) as archive:
        rows = load_split(archive, split)
    if limit:
        rows = rows[:limit]
    groups: dict[str, list[dict]] = {}
    for row in rows:
        groups.setdefault(row["document_id"], []).append(row)

    features: list[list[float]] = []
    labels: list[int] = []
    groups_out: list[dict] = []
    for document_id, group in groups.items():
        index = build_document_index(group)
        for row in group:
            prepared = prepare_row(row, index)
            row_features = []
            for span_index, candidate in prepared:
                row_features.append((span_index, [candidate[name] for name in FEATURES]))
                features.append([candidate[name] for name in FEATURES])
                labels.append(1 if span_index in row["gold"] else 0)
            groups_out.append({"row": row, "candidates": row_features})
    return features, labels, groups_out


def metrics(groups: list[dict], predictions: list[int], top_k: int = 4) -> dict:
    hits = any_gold = total_gold = 0
    reciprocal = 0.0
    for group, selected in zip(groups, predictions):
        gold = group["row"]["gold"]
        found = gold & set(selected[:top_k])
        hits += len(found)
        total_gold += len(gold)
        any_gold += bool(found)
        for position, span_index in enumerate(selected[:top_k], 1):
            if span_index in gold:
                reciprocal += 1.0 / position
                break
    cases = len(groups)
    return {
        "span_recall_at_k": round(hits / max(1, total_gold), 4),
        "any_gold_at_k": round(any_gold / max(1, cases), 4),
        "mrr_at_k": round(reciprocal / max(1, cases), 4),
        "cases": cases,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive")
    parser.add_argument("--limit", type=int, help="Optional row limit for quick runs.")
    parser.add_argument("--model", choices=("hist", "logistic"), default="hist")
    parser.add_argument("--save", help="Optional path to persist the trained model bundle.")
    args = parser.parse_args()

    started = perf_counter()
    print("collecting train features...", flush=True)
    train_x, train_y, _ = collect(args.archive, "train", args.limit)
    print(f"train candidates={len(train_x)} positives={sum(train_y)} "
          f"elapsed={perf_counter() - started:.0f}s", flush=True)
    print("collecting dev features...", flush=True)
    dev_x, dev_y, dev_groups = collect(args.archive, "dev")
    print(f"dev candidates={len(dev_x)} positives={sum(dev_y)} "
          f"elapsed={perf_counter() - started:.0f}s", flush=True)

    from sklearn.ensemble import HistGradientBoostingClassifier
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    if args.model == "hist":
        model = HistGradientBoostingClassifier(
            max_iter=250, learning_rate=0.08, max_leaf_nodes=31,
            min_samples_leaf=40, l2_regularization=1.0, random_state=0,
        )
    else:
        model = make_pipeline(
            StandardScaler(),
            LogisticRegression(max_iter=2000, class_weight="balanced", random_state=0),
        )
    sample_weight = [5.0 if label else 1.0 for label in train_y]
    if args.model == "hist":
        model.fit(train_x, train_y, sample_weight=sample_weight)
    else:
        # The logistic pipeline balances classes internally; sample weights are
        # not routed through Pipeline.fit.
        model.fit(train_x, train_y)
    print(f"trained {args.model} in {perf_counter() - started:.0f}s", flush=True)

    # Predict per row so the top-4 is selected within the row's candidate set.
    offset = 0
    predictions = []
    for group in dev_groups:
        size = len(group["candidates"])
        probabilities = model.predict_proba(dev_x[offset:offset + size])[:, 1]
        offset += size
        order = sorted(range(size), key=lambda i: -probabilities[i])
        predictions.append([group["candidates"][i][0] for i in order])
    report = {
        "benchmark": "ContractNLI supervised evidence reranking",
        "model": args.model,
        "features": FEATURES,
        "train_candidates": len(train_x),
        "train_positives": sum(train_y),
        "dev_candidates": len(dev_x),
        "dev_positives": sum(dev_y),
        "elapsed_seconds": round(perf_counter() - started, 1),
        **metrics(dev_groups, predictions),
    }
    if args.save:
        from pathlib import Path
        import joblib
        destination = Path(args.save)
        destination.parent.mkdir(parents=True, exist_ok=True)
        joblib.dump({
            "model": model,
            "features": FEATURES,
            "metadata": {
                "benchmark": report["benchmark"],
                "train_split": "train",
                "evaluation_split": "dev",
                "train_candidates": len(train_x),
                "dev_span_recall_at_4": report["span_recall_at_k"],
            },
        }, destination)
        report["saved_to"] = str(destination)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
