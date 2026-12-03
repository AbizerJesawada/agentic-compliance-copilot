"""Optional learned evidence reranker.

A HistGradientBoosting model trained on ContractNLI's official train split
combines lexical, BM25, contextual, decomposition, and hard-compliance features.
On the dev split it raised span recall@4 from 0.4308 to 0.5236.

The reranker is **off by default** (``COMPLIANCE_LEARNED_RERANK=1`` enables it)
because the training distribution is contract evidence, not every policy corpus.
It is deterministic and every match keeps its component scores for audit.
"""

from __future__ import annotations

import math
import re
import threading
from collections import Counter

from app.core.config import settings

STOP = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "has", "have",
    "in", "is", "it", "its", "of", "on", "or", "that", "the", "their", "this", "to",
    "was", "were", "will", "with", "shall", "must", "may", "not", "any", "all",
}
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

_bundle = None
_lock = threading.Lock()
_unavailable = False


def _tokenize(text: str) -> list[str]:
    result = []
    for word in re.findall(r"[a-z0-9]+", (text or "").lower()):
        if word in STOP or len(word) < 2:
            continue
        if word.endswith("ies") and len(word) > 4:
            word = word[:-3] + "y"
        elif word.endswith("s") and not word.endswith("ss") and len(word) > 3:
            word = word[:-1]
        result.append(word)
    return result


def _term_set(text: str) -> set[str]:
    return {word for word in _tokenize(text) if len(word) >= 4}


def _idf_weights(documents: list[set[str]]) -> dict[str, float]:
    frequencies = Counter(term for document in documents for term in document)
    return {
        term: math.log1p((len(documents) - count + 0.5) / (count + 0.5))
        for term, count in frequencies.items()
    }


def _bm25_scores(query_terms: list[str], documents: list[list[str]]) -> list[float]:
    if not query_terms or not documents:
        return [0.0] * len(documents)
    lengths = [len(document) for document in documents]
    average = sum(lengths) / max(1, len(lengths))
    frequencies = [Counter(document) for document in documents]
    document_frequency = Counter(term for row in frequencies for term in row)
    total = len(documents)
    scores = []
    for row, length in zip(frequencies, lengths):
        score = 0.0
        for term in query_terms:
            frequency = row.get(term, 0)
            if not frequency:
                continue
            idf = math.log(1 + (total - document_frequency[term] + 0.5)
                           / (document_frequency[term] + 0.5))
            denominator = frequency + 1.5 * (1 - 0.75 + 0.75 * length / max(1.0, average))
            score += idf * frequency * 2.5 / denominator
        scores.append(score)
    return scores


def _char_ngrams(text: str, n: int = 4) -> set[str]:
    cleaned = re.sub(r"\s+", " ", (text or "").lower()).strip()
    if len(cleaned) < n:
        return {cleaned} if cleaned else set()
    return {cleaned[index:index + n] for index in range(len(cleaned) - n + 1)}


def _cosine(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / math.sqrt(len(left) * len(right))


def _sub_queries(text: str) -> list[set[str]]:
    parts = [part.strip() for part in CLAUSE_SPLIT.split(text) if part and part.strip()]
    queries = [query for query in (_term_set(part) for part in parts) if len(query) >= 2]
    full = _term_set(text)
    return queries if len(queries) >= 2 else [full]


def _evidence_bonus(hypothesis: str, span: str) -> float:
    bonus = 0.0
    query_numbers = set(NUMBER.findall(hypothesis))
    span_numbers = set(NUMBER.findall(span))
    if query_numbers:
        bonus += 0.6 * len(query_numbers & span_numbers) / len(query_numbers)
    if bool(NEGATION.search(hypothesis)) == bool(NEGATION.search(span)):
        bonus += 0.25
    if ({match.group(0).lower() for match in MODAL.finditer(hypothesis)}
            & {match.group(0).lower() for match in MODAL.finditer(span)}):
        bonus += 0.15
    return bonus


def load_bundle() -> dict | None:
    global _bundle, _unavailable
    if _bundle is not None or _unavailable:
        return _bundle
    with _lock:
        if _bundle is not None or _unavailable:
            return _bundle
        path = settings.learned_rerank_model
        if not path.exists():
            _unavailable = True
            return None
        try:
            import joblib
            _bundle = joblib.load(path)
        except Exception:
            _unavailable = True
            return None
    return _bundle


def available() -> bool:
    return load_bundle() is not None


def _rank(values: list[float]) -> dict[int, float]:
    order = sorted(range(len(values)), key=lambda index: -values[index])
    return {
        index: 1.0 / (position + 1)
        for position, index in enumerate(order)
        if position < 20
    }


def _features(query: str, matches: list[dict]) -> list[list[float]]:
    texts = [match.get("text", "") or "" for match in matches]
    terms = [_term_set(text) for text in texts]
    weights = _idf_weights(terms)
    query_terms = _term_set(query)
    total_weight = max(1e-9, sum(weights.get(term, 0.0) for term in query_terms))

    # Build context within each source document, preserving source order.
    groups: dict[str, list[int]] = {}
    for index, match in enumerate(matches):
        metadata = match.get("metadata") or {}
        source = str(metadata.get("source_path") or metadata.get("chunks_file") or index)
        groups.setdefault(source, []).append(index)
    context_terms = list(terms)
    position: dict[int, tuple[float, float, float]] = {}
    for indices in groups.values():
        indices.sort(key=lambda index: (matches[index].get("metadata") or {}).get("chunk_index", index))
        for order, index in enumerate(indices):
            window = indices[max(0, order - 1):order + 2]
            context_terms[index] = set().union(*(terms[item] for item in window))
            position[index] = (
                order / max(1, len(indices) - 1),
                1.0 if order == 0 else 0.0,
                1.0 if order == len(indices) - 1 else 0.0,
            )

    weighted_scores = [
        sum(weights.get(term, 0.0) for term in query_terms & row) for row in terms
    ]
    lexical_scores = [len(query_terms & row) for row in terms]
    bm25_scores = _bm25_scores(_tokenize(query), [_tokenize(text) for text in texts])
    bm25_max = max(bm25_scores, default=1.0)
    context_scores = [
        sum(weights.get(term, 0.0) for term in query_terms & context_terms[index]) / total_weight
        for index in range(len(texts))
    ]
    clauses = _sub_queries(query)
    decompose_sum = [0.0] * len(texts)
    decompose_max = [0.0] * len(texts)
    for clause in clauses:
        clause_weight = max(1e-9, sum(weights.get(term, 0.0) for term in clause))
        for index, row in enumerate(terms):
            score = sum(weights.get(term, 0.0) for term in clause & row) / clause_weight
            decompose_sum[index] += score
            decompose_max[index] = max(decompose_max[index], score)
    if clauses:
        decompose_sum = [score / len(clauses) for score in decompose_sum]
    evidence_scores = [
        weighted_scores[index] / total_weight + _evidence_bonus(query, texts[index])
        for index in range(len(texts))
    ]

    rank_weighted = _rank(weighted_scores)
    rank_bm25 = _rank(bm25_scores)
    rank_context = _rank(context_scores)
    rank_decompose = _rank(decompose_sum)
    rank_evidence = _rank(evidence_scores)
    query_chars = _char_ngrams(query)

    rows = []
    for index, text in enumerate(texts):
        matched = query_terms & terms[index]
        relative, is_first, is_last = position.get(index, (0.0, 0.0, 0.0))
        rows.append([
            sum(weights.get(term, 0.0) for term in matched) / total_weight,
            len(matched) / max(1, len(query_terms)),
            bm25_scores[index] / max(1e-9, bm25_max),
            context_scores[index],
            decompose_sum[index],
            decompose_max[index],
            len(matched) / max(1, len(query_terms | terms[index])),
            evidence_scores[index],
            _cosine(query_chars, _char_ngrams(text)),
            math.log1p(len(_tokenize(text))),
            relative,
            is_first,
            is_last,
            rank_weighted.get(index, 0.0),
            rank_bm25.get(index, 0.0),
            rank_context.get(index, 0.0),
            rank_decompose.get(index, 0.0),
            rank_evidence.get(index, 0.0),
        ])
    return rows


def rerank(query: str, matches: list[dict]) -> list[dict]:
    bundle = load_bundle()
    if bundle is None or not matches:
        return matches
    rows = _features(query, matches)
    model = bundle["model"]
    features = bundle.get("features") or []
    if features and len(features) != len(rows[0]):
        return matches
    probabilities = model.predict_proba(rows)[:, 1]
    enriched = []
    for match, probability in zip(matches, probabilities):
        enriched.append({**match, "learned_score": round(float(probability), 6)})
    return sorted(enriched, key=lambda item: item["learned_score"], reverse=True)
