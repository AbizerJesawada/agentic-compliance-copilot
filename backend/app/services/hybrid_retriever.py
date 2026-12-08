"""Backwards-compatible entry point for hybrid retrieval.

The implementation lives in :mod:`app.retrieval.service`. This module keeps the
long-standing ``hybrid_search`` import path used across the API layer and
re-exports the scoring helpers so older imports keep working.
"""

from app.retrieval.service import (  # noqa: F401
    DEFAULT_KEYWORD_WEIGHT,
    DEFAULT_SEMANTIC_WEIGHT,
    bm25_scores,
    explain,
    fuse_matches,
    inverse_document_frequency,
    reciprocal_rank_fusion,
    rerank,
    search,
    semantic_score,
    weighted_lexical_score,
)


def hybrid_search(
    query: str,
    top_k: int = 5,
    semantic_weight: float = DEFAULT_SEMANTIC_WEIGHT,
    keyword_weight: float = DEFAULT_KEYWORD_WEIGHT,
    *,
    include_history: bool = False,
) -> dict:
    """Dense + BM25 + IDF-weighted lexical retrieval fused with weighted RRF.

    ``semantic_weight`` / ``keyword_weight`` weight the rank contributions; the
    keyword budget is split evenly between BM25 and weighted lexical coverage.
    """
    if not query.strip():
        raise ValueError("Search query cannot be empty.")

    if top_k < 1:
        raise ValueError("top_k must be at least 1.")

    if abs((semantic_weight + keyword_weight) - 1) > 1e-9:
        raise ValueError("semantic_weight and keyword_weight must add up to 1.")

    result = search(
        query,
        top_k=top_k,
        semantic_weight=semantic_weight,
        keyword_weight=keyword_weight,
        **({"include_history": True} if include_history else {}),
    )
    result["retrieval_method"] = "hybrid"
    return result
