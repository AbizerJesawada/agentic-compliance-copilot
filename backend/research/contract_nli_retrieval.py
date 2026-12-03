"""Retrieval experiments for ContractNLI evidence selection.

Research harness comparing lexical overlap, document-local term weighting,
BM25, dense bi-encoder retrieval, reciprocal-rank fusion, cross-encoder
reranking, and NLI-based evidence reranking on official ContractNLI splits.

Development data selects the configuration; the test split is reserved for a
single final evaluation.
"""

from __future__ import annotations

import argparse
import json
import math
import re
from collections import Counter
from pathlib import PurePosixPath
from time import perf_counter
from zipfile import ZipFile

STOP = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "has", "have",
    "in", "is", "it", "its", "of", "on", "or", "that", "the", "their", "this", "to",
    "was", "were", "will", "with", "shall", "must", "may", "not", "any", "all",
}


def tokenize(text: str) -> list[str]:
    words = re.findall(r"[a-z0-9]+", text.lower())
    result = []
    for word in words:
        if word in STOP or len(word) < 2:
            continue
        if word.endswith("ies") and len(word) > 4:
            word = word[:-3] + "y"
        elif word.endswith("s") and not word.endswith("ss") and len(word) > 3:
            word = word[:-1]
        result.append(word)
    return result


def term_set(text: str) -> set[str]:
    return {word for word in tokenize(text) if len(word) >= 4}


NEGATION = re.compile(
    r"\b(?:not|no|never|without|except|unless|excluding|prohibit(?:ed)?|"
    r"shall\s+not|must\s+not|may\s+not)\b",
    re.IGNORECASE,
)
NUMBER = re.compile(r"\b\d+(?:\.\d+)?\b")
MODAL = re.compile(r"\b(?:shall|must|will|may|should|required|entitled|permitted)\b", re.IGNORECASE)
CLAUSE_SPLIT = re.compile(
    r"(?:;|,\s*(?:and|or|but|which|that|unless|except|provided|whereas)\b|"
    r"\b(?:and|or|but|unless|except)\b)",
    re.IGNORECASE,
)


def sub_queries(text: str) -> list[set[str]]:
    """Decompose a hypothesis into independently retrievable clauses.

    A single long hypothesis dilutes the lexical signal: one clause can match a
    span while the rest of the sentence does not. Splitting on coordination and
    relativisers lets each clause contribute its own ranking. Clauses with fewer
    than two content terms are folded back into the full query.
    """
    parts = [part.strip() for part in CLAUSE_SPLIT.split(text) if part and part.strip()]
    queries = [term_set(part) for part in parts]
    queries = [query for query in queries if len(query) >= 2]
    full = term_set(text)
    if len(queries) < 2:
        return [full]
    return queries


def evidence_bonus(hypothesis: str, span: str) -> float:
    """Reward spans that agree with the claim on hard compliance signals.

    Numeric limits, negation polarity, and deontic modality are exactly the
    features auditors care about. A span that matches the claim's "72 hours" or
    its prohibition cue is more likely to be the governing evidence than a
    merely topical neighbour.
    """
    bonus = 0.0
    query_numbers = set(NUMBER.findall(hypothesis))
    span_numbers = set(NUMBER.findall(span))
    if query_numbers:
        bonus += 0.6 * len(query_numbers & span_numbers) / len(query_numbers)
    query_negated = bool(NEGATION.search(hypothesis))
    span_negated = bool(NEGATION.search(span))
    if query_negated == span_negated:
        bonus += 0.25
    query_modals = {match.group(0).lower() for match in MODAL.finditer(hypothesis)}
    span_modals = {match.group(0).lower() for match in MODAL.finditer(span)}
    if query_modals & span_modals:
        bonus += 0.15
    return bonus


def idf_weights(documents: list[set[str]]) -> dict[str, float]:
    frequencies = Counter(term for document in documents for term in document)
    return {
        term: math.log1p((len(documents) - count + 0.5) / (count + 0.5))
        for term, count in frequencies.items()
    }


class BM25:
    def __init__(self, documents: list[list[str]], k1: float = 1.5, b: float = 0.75):
        self.documents = documents
        self.k1, self.b = k1, b
        self.lengths = [len(document) for document in documents]
        self.average = sum(self.lengths) / max(1, len(self.lengths))
        self.term_frequencies = [Counter(document) for document in documents]
        self.document_frequencies = Counter(
            term for frequencies in self.term_frequencies for term in frequencies
        )
        self.size = max(1, len(documents))

    def scores(self, query: list[str]) -> list[float]:
        result = []
        for frequencies, length in zip(self.term_frequencies, self.lengths):
            score = 0.0
            for term in query:
                frequency = frequencies.get(term, 0)
                if not frequency:
                    continue
                idf = math.log(
                    1 + (self.size - self.document_frequencies[term] + 0.5)
                    / (self.document_frequencies[term] + 0.5)
                )
                denominator = frequency + self.k1 * (
                    1 - self.b + self.b * length / max(self.average, 1e-9)
                )
                score += idf * frequency * (self.k1 + 1) / denominator
            result.append(score)
        return result


def load_split(archive: ZipFile, split: str) -> list[dict]:
    names = [name for name in archive.namelist() if PurePosixPath(name).name == f"{split}.json"]
    if len(names) != 1:
        raise ValueError(f"Expected one {split}.json in the archive.")
    payload = json.loads(archive.read(names[0]))
    rows = []
    for document in payload["documents"]:
        text = document["text"]
        spans = [text[start:end] for start, end in document["spans"]]
        for identifier, annotation in document["annotation_sets"][0]["annotations"].items():
            rows.append({
                "document_id": document["id"],
                "hypothesis": payload["labels"][identifier]["hypothesis"],
                "spans": spans,
                "gold": set(annotation["spans"]),
                "label": annotation["choice"],
            })
    return rows


def rank(scores: list[float], limit: int) -> list[int]:
    return sorted(range(len(scores)), key=lambda index: -scores[index])[:limit]


def reciprocal_fusion(rankings: list[list[int]], k: int = 60) -> list[int]:
    scores: dict[int, float] = {}
    for ranking in rankings:
        for position, index in enumerate(ranking):
            scores[index] = scores.get(index, 0.0) + 1.0 / (k + position + 1)
    return sorted(scores, key=lambda index: -scores[index])


def weighted_fusion(
    rankings: list[list[int]],
    weights: list[float],
    k: int = 60,
) -> list[int]:
    """Reciprocal-rank fusion with per-retriever weights.

    Mirrors ``app.retrieval.service.reciprocal_rank_fusion`` so the research
    numbers describe the shipped configuration rather than an idealised variant.
    """
    scores: dict[int, float] = {}
    for weight, ranking in zip(weights, rankings):
        for position, index in enumerate(ranking):
            scores[index] = scores.get(index, 0.0) + weight / (k + position + 1)
    return sorted(scores, key=lambda index: -scores[index])


# Ranker order is (dense, bm25, idf-weighted lexical). The development split
# selects one of these; the test split is then evaluated once with the winner.
FUSION_SWEEP: dict[str, list[float]] = {
    "fusion_dense70": [0.70, 0.15, 0.15],
    "fusion_balanced": [0.34, 0.33, 0.33],
    "fusion_lexical50": [0.20, 0.30, 0.50],
    "fusion_lexical60": [0.15, 0.25, 0.60],
    "fusion_lexical70": [0.10, 0.20, 0.70],
}


def metrics(rows: list[dict], predictions: dict[str, list[int]], top_k: int = 4) -> dict:
    hits = any_gold = 0
    total_gold = 0
    reciprocal = 0.0
    for row in rows:
        selected = predictions[row["id"]][:top_k]
        found = row["gold"] & set(selected)
        hits += len(found)
        total_gold += len(row["gold"])
        any_gold += bool(found)
        for position, index in enumerate(selected, 1):
            if index in row["gold"]:
                reciprocal += 1.0 / position
                break
    cases = len(rows)
    return {
        "span_recall_at_k": round(hits / max(1, total_gold), 4),
        "any_gold_at_k": round(any_gold / max(1, cases), 4),
        "mrr_at_k": round(reciprocal / max(1, cases), 4),
        "cases": cases,
    }


def evaluate(path: str, split: str, limit: int | None, *, dense: bool, rerank: bool, nli: bool,
             sweep: bool = False):
    started = perf_counter()
    with ZipFile(path) as archive:
        rows = load_split(archive, split)
    if limit:
        rows = rows[:limit]
    for index, row in enumerate(rows):
        row["id"] = index
    groups: dict[str, list[dict]] = {}
    for row in rows:
        groups.setdefault(row["document_id"], []).append(row)

    methods = [
        "lexical", "weighted", "bm25", "rrf_lexical_bm25",
        "weighted_context", "weighted_decompose_sum", "weighted_decompose_max",
        "weighted_evidence", "hybrid_v2",
    ]
    if dense:
        methods += ["dense", "rrf_all", "production_fusion"]
    if dense and sweep:
        methods += [name for name in FUSION_SWEEP if name != "fusion_dense70"]
    if rerank:
        methods += ["bm25_rerank"]
    if nli:
        methods += ["bm25_nli"]

    predictions: dict[str, dict[str, list[int]]] = {name: {} for name in methods}

    encoder = None
    if dense or rerank or nli:
        from sentence_transformers import SentenceTransformer
        encoder = SentenceTransformer("all-MiniLM-L6-v2")
        print(f"loaded bi-encoder in {perf_counter() - started:.1f}s", flush=True)

    reranker = None
    if rerank:
        from sentence_transformers import CrossEncoder
        reranker = CrossEncoder("cross-encoder/ms-marco-MiniLM-L-6-v2", max_length=512, device="cpu")
        print(f"loaded reranker in {perf_counter() - started:.1f}s", flush=True)

    nli_model = None
    if nli:
        from sentence_transformers import CrossEncoder
        nli_model = CrossEncoder("cross-encoder/nli-deberta-v3-xsmall", max_length=512, device="cpu")
        print(f"loaded NLI model in {perf_counter() - started:.1f}s", flush=True)

    for group_number, (document_id, group) in enumerate(groups.items(), 1):
        spans = group[0]["spans"]
        span_terms = [term_set(span) for span in spans]
        # Contextual chunking: a span is scored together with its immediate
        # neighbours, which recovers evidence that was split across sentence
        # boundaries while still returning the original span index.
        context_terms = [
            set().union(*span_terms[max(0, index - 1):index + 2])
            for index in range(len(spans))
        ]
        weights = idf_weights(span_terms)
        bm25 = BM25([tokenize(span) for span in spans])
        span_embeddings = None
        if encoder is not None:
            span_embeddings = encoder.encode(spans, convert_to_tensor=True, show_progress_bar=False)
            from sentence_transformers import util
            hypothesis_embeddings = encoder.encode(
                [row["hypothesis"] for row in group], convert_to_tensor=True, show_progress_bar=False,
            )
            similarities = util.cos_sim(hypothesis_embeddings, span_embeddings)

        for row_index, row in enumerate(group):
            query_terms = term_set(row["hypothesis"])
            lexical_scores = [len(query_terms & terms) for terms in span_terms]
            weighted_scores = [sum(weights.get(term, 0.0) for term in query_terms & terms)
                               for terms in span_terms]
            bm25_scores = bm25.scores(tokenize(row["hypothesis"]))
            lexical = rank(lexical_scores, 20)
            weighted = rank(weighted_scores, 20)
            bm = rank(bm25_scores, 20)
            predictions["lexical"][row["id"]] = lexical[:4]
            predictions["weighted"][row["id"]] = weighted[:4]
            predictions["bm25"][row["id"]] = bm[:4]
            predictions["rrf_lexical_bm25"][row["id"]] = reciprocal_fusion([lexical, bm])[:4]

            total_weight = max(1e-9, sum(weights.get(term, 0.0) for term in query_terms))
            context_scores = [
                sum(weights.get(term, 0.0) for term in query_terms & terms) / total_weight
                for terms in context_terms
            ]
            decomposed = sub_queries(row["hypothesis"])
            decompose_sum = [0.0] * len(spans)
            decompose_max = [0.0] * len(spans)
            for clause in decomposed:
                clause_weight = max(1e-9, sum(weights.get(term, 0.0) for term in clause))
                for index, terms in enumerate(span_terms):
                    score = sum(weights.get(term, 0.0) for term in clause & terms) / clause_weight
                    decompose_sum[index] += score
                    decompose_max[index] = max(decompose_max[index], score)
            if decomposed:
                decompose_sum = [score / len(decomposed) for score in decompose_sum]
            evidence_scores = [
                weighted_scores[index] / total_weight + evidence_bonus(row["hypothesis"], span)
                for index, span in enumerate(spans)
            ]
            context_ranking = rank(context_scores, 20)
            decompose_sum_ranking = rank(decompose_sum, 20)
            decompose_max_ranking = rank(decompose_max, 20)
            evidence_ranking = rank(evidence_scores, 20)
            predictions["weighted_context"][row["id"]] = context_ranking[:4]
            predictions["weighted_decompose_sum"][row["id"]] = decompose_sum_ranking[:4]
            predictions["weighted_decompose_max"][row["id"]] = decompose_max_ranking[:4]
            predictions["weighted_evidence"][row["id"]] = evidence_ranking[:4]
            predictions["hybrid_v2"][row["id"]] = weighted_fusion(
                [weighted, context_ranking, decompose_sum_ranking, evidence_ranking],
                [0.40, 0.20, 0.20, 0.20],
            )[:4]
            if span_embeddings is not None:
                dense_ranking = rank(similarities[row_index].tolist(), 20)
                predictions["dense"][row["id"]] = dense_ranking[:4]
                predictions["rrf_all"][row["id"]] = reciprocal_fusion(
                    [lexical, weighted, bm, dense_ranking]
                )[:4]
                predictions["production_fusion"][row["id"]] = weighted_fusion(
                    [dense_ranking, bm, weighted],
                    [0.34, 0.33, 0.33],
                )[:4]
                if sweep:
                    for name, fusion_weights in FUSION_SWEEP.items():
                        if name == "fusion_dense70":
                            continue
                        predictions[name][row["id"]] = weighted_fusion(
                            [dense_ranking, bm, weighted], fusion_weights,
                        )[:4]
            if reranker is not None:
                candidates = bm[:20]
                pairs = [(row["hypothesis"], spans[index]) for index in candidates]
                scores = reranker.predict(pairs)
                order = sorted(range(len(candidates)), key=lambda i: -float(scores[i]))
                predictions["bm25_rerank"][row["id"]] = [candidates[i] for i in order[:4]]
            if nli_model is not None:
                candidates = bm[:20]
                pairs = [(spans[index], row["hypothesis"]) for index in candidates]
                probabilities = nli_model.predict(pairs, apply_softmax=True)
                # A span is relevant evidence when it entails or contradicts the claim.
                scores = [float(probability[1]) + float(probability[0]) for probability in probabilities]
                order = sorted(range(len(candidates)), key=lambda i: -scores[i])
                predictions["bm25_nli"][row["id"]] = [candidates[i] for i in order[:4]]
        if group_number % 10 == 0:
            print(f"  document {group_number}/{len(groups)} elapsed={perf_counter() - started:.0f}s",
                  flush=True)

    report = {
        "benchmark": "ContractNLI retrieval research",
        "split": split,
        "elapsed_seconds": round(perf_counter() - started, 1),
        "methods": {},
    }
    for name in methods:
        report["methods"][name] = metrics(rows, predictions[name], 4)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive")
    parser.add_argument("--split", default="dev", choices=("dev", "test"))
    parser.add_argument("--limit", type=int)
    parser.add_argument("--no-dense", action="store_true")
    parser.add_argument("--rerank", action="store_true")
    parser.add_argument("--nli", action="store_true")
    parser.add_argument("--sweep", action="store_true", help="Evaluate fusion-weight variants.")
    args = parser.parse_args()
    print(json.dumps(evaluate(
        args.archive, args.split, args.limit, dense=not args.no_dense,
        rerank=args.rerank, nli=args.nli, sweep=args.sweep,
    ), indent=2))
