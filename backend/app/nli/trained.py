"""Trained ContractNLI classifier backend.

The dev-split experiment selected a TF-IDF (word + character) logistic
regression with explicit compliance features. It reached 0.6523 macro-F1 on
dev, versus 0.4136 for the zero-shot cross-encoder. The model is still optional:
contradiction precision is only 0.4074, so it is not safe to make consequential
compliance decisions from it without human review.

The bundle is produced by ``python -m research.contract_nli_train_nli ... --save``.
"""

from __future__ import annotations

import math
import re
import threading
from collections import Counter
from typing import Sequence

import numpy as np
from scipy.sparse import csr_matrix, hstack

from app.core.config import settings
from app.nli.types import NLIPrediction, NLIUnavailable

STOP = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "has", "have",
    "in", "is", "it", "its", "of", "on", "or", "that", "the", "their", "this", "to",
    "was", "were", "will", "with", "shall", "must", "may", "not", "any", "all",
}
NUMBER = re.compile(r"\b\d+(?:\.\d+)?\b")
NEGATION = re.compile(
    r"\b(?:not|no|never|without|except|unless|excluding|prohibit(?:ed)?|"
    r"shall\s+not|must\s+not|may\s+not)\b",
    re.IGNORECASE,
)
MODAL = re.compile(r"\b(?:shall|must|will|may|should|required|entitled|permitted)\b", re.IGNORECASE)
SENTENCE = re.compile(r"(?<=[.!?])\s+")

_bundle = None
_lock = threading.Lock()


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


def _dense_features(premise: str, hypothesis: str) -> list[float]:
    spans = [part.strip() for part in SENTENCE.split(premise or "") if part.strip()]
    if not spans:
        spans = [premise or ""]
    span_terms = [_term_set(span) for span in spans]
    weights = _idf_weights(span_terms)
    query_terms = _term_set(hypothesis)
    evidence_terms = _term_set(premise)
    total_weight = max(1e-9, sum(weights.get(term, 0.0) for term in query_terms))
    coverage = sum(weights.get(term, 0.0) for term in query_terms & evidence_terms) / total_weight
    numbers = set(NUMBER.findall(hypothesis))
    evidence_numbers = set(NUMBER.findall(premise))
    selected = list(range(min(4, len(spans))))
    return [
        coverage,
        len(query_terms & evidence_terms) / max(1, len(query_terms)),
        len(query_terms & evidence_terms) / max(1, len(query_terms | evidence_terms)),
        float(bool(numbers) and bool(numbers & evidence_numbers)),
        float(bool(numbers) and not (numbers & evidence_numbers)),
        float(bool(NEGATION.search(hypothesis)) == bool(NEGATION.search(premise))),
        float(bool({match.group(0).lower() for match in MODAL.finditer(hypothesis)}
                   & {match.group(0).lower() for match in MODAL.finditer(premise)})),
        len(selected) / 4.0,
        min(1.0, len((premise or "").split()) / 200.0),
        min(1.0, len((hypothesis or "").split()) / 60.0),
    ]


def load_bundle() -> dict:
    global _bundle
    if _bundle is not None:
        return _bundle
    with _lock:
        if _bundle is not None:
            return _bundle
        path = settings.nli_trained_model
        if not path.exists():
            raise NLIUnavailable(f"Trained NLI model not found at {path}.")
        try:
            import joblib
            _bundle = joblib.load(path)
        except Exception as error:  # pragma: no cover - depends on local artifact
            raise NLIUnavailable(
                f"Trained NLI model could not be loaded: {type(error).__name__}"
            ) from error
    return _bundle


def available() -> bool:
    try:
        load_bundle()
        return True
    except NLIUnavailable:
        return False


def classify_pairs(pairs: Sequence[tuple[str, str]]) -> list[NLIPrediction]:
    if not pairs:
        return []
    bundle = load_bundle()
    vectorizer = bundle["vectorizer"]
    model = bundle["model"]
    threshold = float(bundle.get("threshold", 0.0))
    texts = [f"{premise} \n[CLAIM]\n {hypothesis}" for premise, hypothesis in pairs]
    text_features = vectorizer.transform(texts)
    dense = csr_matrix(np.asarray(
        [_dense_features(premise, hypothesis) for premise, hypothesis in pairs],
        dtype=float,
    ))
    probabilities = model.predict_proba(hstack([text_features, dense]))
    classes = list(model.classes_)
    results = []
    for row in probabilities:
        mapped = {label: float(value) for label, value in zip(classes, row)}
        contradiction = mapped.get("Contradiction", 0.0)
        entailment = mapped.get("Entailment", 0.0)
        neutral = mapped.get("NotMentioned", 0.0)
        best_label = max(mapped, key=mapped.get)
        best_score = mapped[best_label]
        if best_score < threshold:
            best_label = "NotMentioned"
        results.append(NLIPrediction(
            label=best_label,
            contradiction=round(contradiction, 4),
            entailment=round(entailment, 4),
            neutral=round(neutral, 4),
            confidence=round(best_score, 4),
        ))
    return results
