"""Hybrid retrieval: dense + BM25 + weighted lexical, fused with RRF.

Design notes
------------
* Dense and persisted FTS5 independently supply bounded candidates. BM25 and
  weighted lexical scoring run over their union; lexical-only evidence survives
  dense misses. Both indexes use registry-authoritative version eligibility.
* Reciprocal Rank Fusion (RRF) is used instead of score normalisation because
  the three scorers are not on comparable scales.
* A cross-encoder reranker is available but **off by default**. It is only
  enabled when ``COMPLIANCE_RERANK=1`` because it adds latency and, in the
  ContractNLI experiments, did not beat the fused lexical baseline.
* Every match carries its component scores so the UI and audit trail can
  explain why a passage was retrieved.
"""

from __future__ import annotations

import math
import re
import threading
from collections import Counter
from dataclasses import dataclass
from typing import Iterable, Sequence

from app.core.config import settings

TOKEN_PATTERN = re.compile(r"[a-z0-9]+")
STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "been", "but", "by", "for",
    "from", "has", "have", "if", "in", "into", "is", "it", "its", "of", "on",
    "or", "that", "the", "their", "then", "there", "these", "they", "this",
    "to", "was", "were", "what", "when", "where", "which", "who", "will",
    "with", "would", "shall", "must", "may", "should",
}

BM25_K1 = 1.5
BM25_B = 0.75
RRF_K = 60

# Development-split ContractNLI selected a near-equal split between dense and
# the two lexical rankers. Dense-dominant fusion (0.70/0.15/0.15) scored 0.3941
# span recall@4; this split scores 0.4308, close to the 0.4340 of weighted
# lexical alone while retaining dense recall for paraphrased queries.
DEFAULT_SEMANTIC_WEIGHT = 0.34
DEFAULT_KEYWORD_WEIGHT = 0.66


def tokenize(text: str) -> list[str]:
    return [
        token for token in TOKEN_PATTERN.findall((text or "").lower())
        if token not in STOPWORDS and len(token) > 1
    ]


def normalize_token(token: str) -> str:
    if token.endswith("ies") and len(token) > 4:
        return token[:-3] + "y"
    if token.endswith("s") and not token.endswith("ss") and len(token) > 3:
        return token[:-1]
    return token


def terms(text: str) -> list[str]:
    return [normalize_token(token) for token in tokenize(text)]


def inverse_document_frequency(documents: Sequence[str]) -> dict[str, float]:
    total = max(1, len(documents))
    frequency: Counter[str] = Counter()
    for document in documents:
        frequency.update(set(terms(document)))
    return {
        term: math.log(1 + (total - count + 0.5) / (count + 0.5))
        for term, count in frequency.items()
    }


def weighted_lexical_score(
    query: str,
    document: str,
    idf: dict[str, float] | None = None,
) -> float:
    """IDF-weighted coverage of query terms, normalised to 0..1.

    This mirrors the scorer that won the ContractNLI retrieval experiment: it
    rewards rare query terms and penalises documents that only match common
    ones.
    """
    query_terms = set(terms(query))
    if not query_terms:
        return 0.0
    document_terms = set(terms(document))
    idf = idf or {}
    matched = query_terms & document_terms
    if not matched:
        return 0.0
    total = sum(idf.get(term, 1.0) for term in query_terms)
    if total <= 0:
        return 0.0
    return sum(idf.get(term, 1.0) for term in matched) / total


def bm25_scores(query: str, documents: Sequence[str]) -> list[float]:
    query_terms = terms(query)
    if not query_terms or not documents:
        return [0.0] * len(documents)
    tokenized = [terms(document) for document in documents]
    lengths = [len(tokens) for tokens in tokenized]
    average = sum(lengths) / max(1, len(lengths))
    document_frequency: Counter[str] = Counter()
    for tokens in tokenized:
        document_frequency.update(set(tokens))
    total = len(documents)
    idf = {
        term: math.log(1 + (total - count + 0.5) / (count + 0.5))
        for term, count in document_frequency.items()
    }
    scores = []
    for tokens, length in zip(tokenized, lengths):
        frequencies = Counter(tokens)
        score = 0.0
        for term in query_terms:
            if term not in frequencies:
                continue
            tf = frequencies[term]
            denominator = tf + BM25_K1 * (1 - BM25_B + BM25_B * length / max(1.0, average))
            score += idf.get(term, 0.0) * tf * (BM25_K1 + 1) / denominator
        scores.append(score)
    return scores


def reciprocal_rank_fusion(
    rankings: Iterable[Sequence[int]],
    k: int = RRF_K,
    weights: Sequence[float] | None = None,
) -> dict[int, float]:
    fused: dict[int, float] = {}
    weight_list = list(weights) if weights is not None else [1.0] * 3
    for position, ranking in enumerate(rankings):
        weight = weight_list[position] if position < len(weight_list) else 1.0
        for rank, index in enumerate(ranking):
            fused[index] = fused.get(index, 0.0) + weight / (k + rank + 1)
    return fused


def _ranking(scores: Sequence[float]) -> list[int]:
    return sorted(range(len(scores)), key=lambda index: scores[index], reverse=True)


def semantic_score(distance: float | None) -> float:
    if distance is None:
        return 0.0
    return max(0.0, min(1.0, 1.0 - float(distance)))


_reranker = None
_reranker_lock = threading.Lock()
_reranker_unavailable = False


def load_reranker():
    global _reranker, _reranker_unavailable
    if _reranker is not None or _reranker_unavailable:
        return _reranker
    with _reranker_lock:
        if _reranker is not None or _reranker_unavailable:
            return _reranker
        try:
            from sentence_transformers import CrossEncoder
            _reranker = CrossEncoder(
                settings.rerank_model, max_length=512, device="cpu",
            )
        except Exception:
            _reranker_unavailable = True
            return None
    return _reranker


def rerank(query: str, matches: list[dict]) -> list[dict]:
    model = load_reranker()
    if model is None or not matches:
        return matches
    scores = model.predict([(query, match.get("text", "")) for match in matches])
    for match, score in zip(matches, scores):
        match["rerank_score"] = round(float(score), 4)
    return sorted(matches, key=lambda item: item["rerank_score"], reverse=True)


def fuse_matches(
    query: str,
    matches: list[dict],
    *,
    top_k: int = 5,
    use_rerank: bool | None = None,
    semantic_weight: float = DEFAULT_SEMANTIC_WEIGHT,
    keyword_weight: float = DEFAULT_KEYWORD_WEIGHT,
) -> list[dict]:
    """Score and fuse an already-retrieved candidate list."""
    if not matches:
        return []
    texts = [match.get("text", "") for match in matches]
    idf = inverse_document_frequency(texts)
    lexical = [weighted_lexical_score(query, text, idf) for text in texts]
    bm25 = bm25_scores(query, texts)
    semantic = [semantic_score(match.get("distance")) for match in matches]

    fused = reciprocal_rank_fusion(
        [[index for index in _ranking(semantic) if matches[index].get("distance") is not None],
         [index for index in _ranking(bm25) if bm25[index] > 0],
         [index for index in _ranking(lexical) if lexical[index] > 0]],
        weights=[semantic_weight, keyword_weight / 2, keyword_weight / 2],
    )

    enriched = []
    for index, match in enumerate(matches):
        enriched.append({
            **match,
            "semantic_score": round(semantic[index], 4),
            "keyword_score": round(lexical[index], 4),
            "bm25_score": round(bm25[index], 4),
            "rrf_score": round(fused.get(index, 0.0), 6),
        })
    enriched.sort(key=lambda item: item["rrf_score"], reverse=True)
    seen: set[str] = set()
    unique = []
    for item in enriched:
        text = (item.get("text") or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        unique.append(item)
    enriched = unique

    should_rerank = settings.retrieval_rerank if use_rerank is None else use_rerank
    if should_rerank:
        enriched = rerank(query, enriched)

    if settings.learned_rerank:
        from app.retrieval.learned_rerank import rerank as learned_rerank
        enriched = learned_rerank(query, enriched)

    for item in enriched:
        item["hybrid_score"] = item.get("rrf_score", 0.0)
        item["retrieval_reason"] = explain(item)
    return enriched[:top_k]


def explain(match: dict) -> str:
    reasons = []
    if match.get("semantic_score", 0) >= 0.5:
        reasons.append("semantic similarity")
    if match.get("keyword_score", 0) > 0:
        reasons.append("query-term coverage")
    if match.get("bm25_score", 0) > 0:
        reasons.append("BM25 relevance")
    if match.get("rerank_score") is not None:
        reasons.append("cross-encoder rerank")
    if match.get("learned_score") is not None:
        reasons.append("learned evidence rerank")
    if not reasons:
        return "Returned as a dense candidate with no lexical overlap."
    return "Matched " + ", ".join(reasons) + "."


def search(
    query: str,
    *,
    top_k: int = 5,
    candidate_count: int | None = None,
    use_rerank: bool | None = None,
    semantic_weight: float = DEFAULT_SEMANTIC_WEIGHT,
    keyword_weight: float = DEFAULT_KEYWORD_WEIGHT,
    include_history: bool = False,
) -> dict:
    if not query.strip():
        raise ValueError("Search query cannot be empty.")
    if top_k < 1:
        raise ValueError("top_k must be at least 1.")
    from app.services.vector_store import (
        INDEX_WRITE_LOCK, MAX_CANDIDATES, search_lexical_chunks, search_similar_chunks,
    )

    candidates = min(MAX_CANDIDATES, max(candidate_count or max(top_k * 8, 40), top_k))
    options = {"include_history": True} if include_history else {}
    # Keep both candidate channels on the same upload/delete generation.
    with INDEX_WRITE_LOCK:
        dense = search_similar_chunks(query=query, top_k=candidates, **options)
        lexical = search_lexical_chunks(query=query, top_k=candidates, **options)
    union = {}
    for item in dense.get("matches", []) + lexical.get("matches", []):
        metadata = item.get("metadata") or {}
        identity = (metadata.get("document_id"), item.get("id"))
        if identity not in union:
            union[identity] = item
    matches = fuse_matches(
        query, list(union.values()), top_k=top_k, use_rerank=use_rerank,
        semantic_weight=semantic_weight, keyword_weight=keyword_weight,
    )
    return {
        "query": query,
        "retrieval_method": "hybrid_rrf",
        "semantic_weight": semantic_weight,
        "keyword_weight": keyword_weight,
        "candidate_count": len(union),
        "dense_candidate_count": len(dense.get("matches", [])),
        "lexical_candidate_count": len(lexical.get("matches", [])),
        "include_history": include_history,
        "unique_candidate_count": len({item.get("text", "") for item in matches}),
        "matches": matches,
    }
