"""Lazy NLI wrapper with two optional backends.

* ``trained``: the ContractNLI classifier trained on the official train split
  (dev macro-F1 0.6523). Selected automatically when its artifact is present.
* ``cross_encoder``: zero-shot ``cross-encoder/nli-deberta-v3-xsmall``
  (dev macro-F1 0.4136).

The model is optional at runtime. If weights are unavailable, callers receive a
clear ``NLIUnavailable`` error and can fall back to deterministic checks rather
than silently treating an unavailable verifier as a negative result.
"""

from __future__ import annotations

import threading
from typing import Sequence

from app.core.config import settings
from app.nli.types import NLIPrediction, NLIUnavailable

__all__ = [
    "NLIUnavailable", "NLIPrediction", "available", "classify_pair",
    "classify_pairs", "load_model",
]

_model = None
_lock = threading.Lock()


def _use_trained() -> bool:
    if settings.nli_backend == "trained":
        return True
    if settings.nli_backend == "cross_encoder":
        return False
    return settings.nli_trained_model.exists()


def load_model():
    global _model
    if _model is not None:
        return _model
    with _lock:
        if _model is not None:
            return _model
        try:
            from sentence_transformers import CrossEncoder
            _model = CrossEncoder(settings.nli_model, max_length=512, device="cpu")
        except Exception as error:  # pragma: no cover - depends on local weights
            raise NLIUnavailable(
                f"NLI model {settings.nli_model!r} could not be loaded: {type(error).__name__}"
            ) from error
        return _model


def _probabilities(values: Sequence[float], labels: dict) -> tuple[float, float, float]:
    mapped = {str(label).lower(): float(value) for label, value in zip(labels.values(), values)}
    contradiction = mapped.get("contradiction", mapped.get("label_0", 0.0))
    entailment = mapped.get("entailment", mapped.get("label_1", 0.0))
    neutral = mapped.get("neutral", mapped.get("label_2", 0.0))
    total = contradiction + entailment + neutral
    if total <= 0:
        return 1 / 3, 1 / 3, 1 / 3
    return contradiction / total, entailment / total, neutral / total


def classify_pairs(pairs: Sequence[tuple[str, str]]) -> list[NLIPrediction]:
    if not pairs:
        return []
    if _use_trained():
        from app.nli import trained
        try:
            return trained.classify_pairs(pairs)
        except NLIUnavailable:
            if settings.nli_backend == "trained":
                raise
            # Auto mode: fall back to the zero-shot backend.
    model = load_model()
    labels = getattr(model.model.config, "id2label", {0: "contradiction", 1: "entailment", 2: "neutral"})
    raw = model.predict(list(pairs), apply_softmax=True)
    results = []
    for values in raw:
        contradiction, entailment, neutral = _probabilities(values, labels)
        best = max(
            (("contradiction", contradiction), ("entailment", entailment), ("neutral", neutral)),
            key=lambda item: item[1],
        )
        results.append(NLIPrediction(
            label=best[0],
            contradiction=round(contradiction, 4),
            entailment=round(entailment, 4),
            neutral=round(neutral, 4),
            confidence=round(best[1], 4),
        ))
    return results


def classify_pair(premise: str, hypothesis: str) -> NLIPrediction:
    return classify_pairs([(premise, hypothesis)])[0]


def available() -> bool:
    if _use_trained():
        from app.nli import trained
        if trained.available():
            return True
        if settings.nli_backend == "trained":
            return False
    try:
        load_model()
        return True
    except NLIUnavailable:
        return False
